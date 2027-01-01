#import "engine.h"

#include <string>
#include <deque>
#include <mutex>
#include <condition_variable>
#include <functional>
#include <thread>
#include <iostream>
#include <sstream>
#include <cstring>
#include <chrono>

#include <atomic>

#include "bitboard.h"
#include "misc.h"
#include "movegen.h"
#include "position.h"
#include "search.h"
#include "tune.h"
#include "uci.h"

using namespace Stockfish;

static std::atomic<bool> gEngineReady{false};

namespace {

// Stockfish assumes well-formed FEN and can access invalid squares before an
// exception is possible. Validate the complete boundary before Position::set.
bool validatedFen(const char *fen, std::string &normalized) {
    if (!fen) return false;
    size_t length = 0;
    while (length < 256 && fen[length]) ++length;
    if (length == 0 || length == 256) return false;
    std::istringstream input(std::string(fen, length));
    std::string fields[6], extra;
    for (auto &field : fields)
        if (!(input >> field)) return false;
    if (input >> extra) return false;
    if (fields[1] != "w" && fields[1] != "b") return false;

    char board[64] = {};
    int rank = 7, file = 0, kings[2] = {}, pawns[2] = {}, pieces[2] = {};
    for (char piece : fields[0]) {
        if (piece == '/') {
            if (file != 8 || rank == 0) return false;
            --rank; file = 0;
        } else if (piece >= '1' && piece <= '8') {
            file += piece - '0';
            if (file > 8) return false;
        } else {
            if (!std::strchr("PNBRQKpnbrqk", piece) || file >= 8) return false;
            int color = piece >= 'a' ? 1 : 0;
            board[rank * 8 + file++] = piece;
            if (++pieces[color] > 16) return false;
            if (piece == 'K' || piece == 'k') ++kings[color];
            if (piece == 'P' || piece == 'p') {
                if (rank == 0 || rank == 7 || ++pawns[color] > 8) return false;
            }
        }
    }
    if (rank != 0 || file != 8 || kings[0] != 1 || kings[1] != 1) return false;

    if (fields[2] != "-") {
        unsigned rights = 0;
        const char *castling = "KQkq";
        for (char right : fields[2]) {
            const char *found = std::strchr(castling, right);
            if (!found) return false;
            unsigned index = unsigned(found - castling);
            if (rights & (1u << index)) return false;
            rights |= 1u << index;
            int kingSquare = index < 2 ? 4 : 60;
            int rookSquare = index < 2 ? (index == 0 ? 7 : 0) : (index == 2 ? 63 : 56);
            if (board[kingSquare] != (index < 2 ? 'K' : 'k')
                || board[rookSquare] != (index < 2 ? 'R' : 'r')) return false;
        }
    }
    if (fields[3] != "-") {
        const std::string &ep = fields[3];
        bool black = fields[1] == "b";
        if (ep.size() != 2 || ep[0] < 'a' || ep[0] > 'h'
            || ep[1] != (black ? '3' : '6')) return false;
        int square = (ep[1] - '1') * 8 + ep[0] - 'a';
        int pushedPawn = square + (black ? 8 : -8);
        int origin = square + (black ? -8 : 8);
        if (board[square] || board[origin] || board[pushedPawn] != (black ? 'P' : 'p'))
            return false;
    }
    for (int i = 4; i < 6; ++i) {
        int number = 0;
        for (char digit : fields[i]) {
            if (digit < '0' || digit > '9') return false;
            number = number * 10 + digit - '0';
            if (number > 1000000) return false;
        }
        if (i == 5 && number == 0) return false;
    }
    normalized = fields[0];
    for (int i = 1; i < 6; ++i) normalized += " " + fields[i];
    return true;
}

bool loadPosition(const char *fen, Position &position, StateInfo &state) {
    std::string normalized;
    if (!validatedFen(fen, normalized)) return false;
    EngineStart();
    for (int i = 0; i < 500 && !gEngineReady.load(); ++i)
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    if (!gEngineReady.load()) return false;
    position.set(normalized, false, &state);
    Color us = position.side_to_move();
    return !(position.attackers_to(position.square<KING>(~us)) & position.pieces(us))
        && popcount(position.checkers()) <= 2;
}

class InBuf : public std::streambuf {
    std::mutex m;
    std::condition_variable cv;
    std::deque<std::string> q;
    std::string cur;
    size_t pos = 0;
protected:
    int underflow() override {
        std::unique_lock<std::mutex> lk(m);
        while (pos >= cur.size()) {
            while (q.empty()) cv.wait(lk);
            cur = q.front(); q.pop_front(); pos = 0;
        }
        return traits_type::to_int_type(cur[pos]);
    }
    int uflow() override {
        int c = underflow();
        if (c != traits_type::eof()) pos++;
        return c;
    }
public:
    void push(const std::string &s) {
        std::lock_guard<std::mutex> lk(m);
        q.push_back(s);
        cv.notify_one();
    }
};

class OutBuf : public std::streambuf {
    std::mutex m;
    std::string line;
    std::function<void(const std::string &)> onLine;
protected:
    int overflow(int c) override {
        if (c == traits_type::eof()) return traits_type::not_eof(c);
        std::string done;
        bool flush = false;
        {
            std::lock_guard<std::mutex> lk(m);
            if (c == '\n') { done.swap(line); flush = true; }
            else line.push_back((char)c);
        }
        if (flush) onLine(done);
        return c;
    }
    std::streamsize xsputn(const char *s, std::streamsize n) override {
        for (std::streamsize i = 0; i < n; i++) overflow((unsigned char)s[i]);
        return n;
    }
public:
    void setHandler(std::function<void(const std::string &)> h) { onLine = std::move(h); }
};

InBuf  gIn;
OutBuf gOut;

#define MAXPV 8
struct Cand { std::string move; bool hasScore = false; bool isMate = false; int score = 0; bool filled = false; };

struct Req { std::string fen; int depth; int elo; int multipv; EngineResultBlock cb; };

std::mutex        gReqMutex;
std::deque<Req>   gQueue;
bool              gBusy = false;
EngineResultBlock gPending = nil;
Cand              gCand[MAXPV + 1];
int               gWantPV = 1;

int    gCurElo    = -1;
int    gCurPV     = -1;

void resetCands() {
    for (int i = 0; i <= MAXPV; i++) gCand[i] = Cand();
}

void applyOptions(int elo, int multipv) {
    if (elo != gCurElo) {
        gCurElo = elo;
        if (elo >= 3190) {
            gIn.push("setoption name UCI_LimitStrength value false\n");
            gIn.push("setoption name Skill Level value 20\n");
        } else if (elo >= 1320) {
            gIn.push("setoption name Skill Level value 20\n");
            gIn.push("setoption name UCI_LimitStrength value true\n");
            gIn.push(std::string("setoption name UCI_Elo value ") + std::to_string(elo) + "\n");
        } else {
            int skill = (elo - 400) * 8 / 919;
            if (skill < 0) skill = 0; if (skill > 8) skill = 8;
            gIn.push("setoption name UCI_LimitStrength value false\n");
            gIn.push(std::string("setoption name Skill Level value ") + std::to_string(skill) + "\n");
        }
    }
    if (multipv != gCurPV) {
        gCurPV = multipv;
        gIn.push(std::string("setoption name MultiPV value ") + std::to_string(multipv) + "\n");
    }
}

void startNext_locked() {
    if (gBusy || gQueue.empty()) return;
    Req r = gQueue.front(); gQueue.pop_front();
    gBusy = true;
    gPending = r.cb;
    gWantPV = r.multipv;
    resetCands();
    applyOptions(r.elo, r.multipv);
    gIn.push(std::string("position fen ") + r.fen + "\n");
    gIn.push(std::string("go depth ") + std::to_string(r.depth) + "\n");
}

void handleLine(const std::string &ln) {

    if (ln.compare(0, 5, "info ") == 0) {
        size_t pvp = ln.find(" pv ");
        if (pvp == std::string::npos) return;
        int idx = 1;
        size_t mp = ln.find(" multipv ");
        if (mp != std::string::npos) { std::istringstream is(ln.substr(mp + 9)); is >> idx; }
        if (idx < 1 || idx > MAXPV) return;

        std::string firstMove;
        { std::istringstream is(ln.substr(pvp + 4)); is >> firstMove; }
        if (firstMove.empty()) return;

        std::lock_guard<std::mutex> lk(gReqMutex);
        if (!gBusy) return;
        Cand &c = gCand[idx];
        c = Cand();
        c.move = firstMove; c.filled = true;
        size_t sp = ln.find(" score ");
        if (sp != std::string::npos) {
            std::istringstream is(ln.substr(sp + 7));
            std::string kind; int val = 0;
            if (is >> kind >> val) {
                if (kind == "cp")   { c.hasScore = true; c.isMate = false; c.score = val; }
                else if (kind == "mate") { c.hasScore = true; c.isMate = true; c.score = val; }
            }
        }
        return;
    }

    if (ln.compare(0, 9, "bestmove ") == 0) {
        std::string bm;
        { std::istringstream is(ln.substr(9)); is >> bm; }

        EngineResultBlock cb = nil;
        EngineLine out[MAXPV] = {};
        int count = 0;
        {
            std::lock_guard<std::mutex> lk(gReqMutex);
            cb = gPending; gPending = nil;
            gBusy = false;
            for (int i = 1; i <= gWantPV && i <= MAXPV; i++) {
                if (!gCand[i].filled) break;
                EngineLine &l = out[count];
                strncpy(l.move, gCand[i].move.c_str(), sizeof(l.move) - 1);
                l.move[sizeof(l.move) - 1] = '\0';
                l.hasScore = gCand[i].hasScore; l.isMate = gCand[i].isMate; l.score = gCand[i].score;
                count++;
            }

            if (count == 0 && bm != "(none)" && bm != "0000" && !bm.empty()) {
                EngineLine &l = out[0];
                strncpy(l.move, bm.c_str(), sizeof(l.move) - 1);
                l.move[sizeof(l.move) - 1] = '\0';
                l.hasScore = false; l.isMate = false; l.score = 0;
                count = 1;
            }
            startNext_locked();
        }
        if (cb) cb(out, count);
    }
}

void engineThread() {
    static char arg0[] = "stockfish";
    char *argv[] = { arg0, nullptr };

    Bitboards::init();
    Position::init();

    static UCIEngine uci(1, argv);
    Tune::init(uci.engine_options());

    gEngineReady.store(true);

    gOut.setHandler(handleLine);
    std::cin.rdbuf(&gIn);
    std::cout.rdbuf(&gOut);

    uci.loop();
}

}

extern "C" void EngineStart(void) {
    static std::once_flag once;
    std::call_once(once, [] {
        std::thread(engineThread).detach();
    });
}

extern "C" void EngineGo(const char *fen, int depth, int elo, int multipv, EngineResultBlock done) {
    Position position;
    StateInfo state;
    if (!loadPosition(fen, position, state)) { if (done) done(nullptr, 0); return; }
    if (multipv < 1) multipv = 1; if (multipv > MAXPV) multipv = MAXPV;
    if (depth < 1) depth = 1; if (depth > 128) depth = 128;
    if (elo < 400) elo = 400; if (elo > 3500) elo = 3500;

    EngineResultBlock cancelled = nil;
    {
        std::lock_guard<std::mutex> lk(gReqMutex);
        if (gQueue.size() >= 4) {
            cancelled = gQueue.front().cb;
            gQueue.pop_front();
        }
        gQueue.push_back(Req{ position.fen(), depth, elo, multipv, [done copy] });
        startNext_locked();
    }
    if (cancelled) cancelled(nullptr, 0);
}

extern "C" bool StockfishFenLegal(const char *fen) {
    Position pos;
    StateInfo si;
    return loadPosition(fen, pos, si);
}

extern "C" bool StockfishInCheck(const char *fen) {
    Position pos;
    StateInfo si;
    return loadPosition(fen, pos, si) && pos.checkers();
}

extern "C" int StockfishLegalMoves(const char *fen, char *out, int maxMoves) {
    if (!out || maxMoves <= 0 || maxMoves > 256) return 0;
    Position pos;
    StateInfo si;
    if (!loadPosition(fen, pos, si)) return 0;

    int n = 0;
    for (const auto &m : MoveList<LEGAL>(pos)) {
        if (n >= maxMoves) break;
        std::string u = UCIEngine::move(m, false);
        std::strncpy(out + n * 6, u.c_str(), 5);
        out[n * 6 + 5] = '\0';
        n++;
    }
    return n;
}
