"""Run the engine FEN boundary against a checked-out Stockfish sf_18 source tree.

Usage: python3 tests/engine_regression.py /path/to/Stockfish/src
Requires Linux and a C++17 compiler (CXX, or c++).
"""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    stockfish = Path(sys.argv[1]).resolve(strict=True)
    root = Path(__file__).resolve().parents[1]
    engine = (root / "engine.mm").read_text(encoding="utf-8")
    helpers = engine.split("namespace {\n", 1)[1].split("class InBuf", 1)[0]
    exports = engine.split('extern "C" bool StockfishFenLegal', 1)[1]
    uci = (stockfish / "uci.cpp").read_text(encoding="utf-8")
    serialization = uci.split("std::string UCIEngine::square", 1)[1]
    serialization = serialization.split("std::string UCIEngine::to_lower", 1)[0]
    prelude = r'''
#include <atomic>
#include <chrono>
#include <cstring>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include "bitboard.h"
#include "movegen.h"
#include "position.h"
#include "uci.h"
using namespace Stockfish;
static std::atomic<bool> gEngineReady{true};
void EngineStart() {}
'''
    tests = r'''
int main() {
    Bitboards::init();
    Position::init();
    int checks = 0;
    auto expect = [&](bool passed, const char *name) {
        ++checks;
        if (!passed) { std::cerr << name << '\n'; std::exit(1); }
    };
    const char *start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
    expect(StockfishFenLegal(start), "start position");
    expect(!StockfishInCheck(start), "start not check");
    char moves[256 * 6] = {};
    expect(StockfishLegalMoves(start, moves, 256) == 20, "20 initial legal moves");
    expect(StockfishLegalMoves(start, nullptr, 256) == 0, "null move buffer");
    expect(StockfishLegalMoves(start, moves, 0) == 0, "zero capacity");
    expect(StockfishLegalMoves(start, moves, 257) == 0, "excessive capacity");
    const char *invalid[] = {
        nullptr, "", "8/8/8/8/8/8/8/8 w - - 0 1",
        "4k3/8/8/8/8/8/8/4KK2 w - - 0 1",
        "4k3/8/8/8/8/8/8/4K4 w - - 0 1",
        "4k3/8/8/8/8/8/8/4K3 x - - 0 1",
        "4k3/8/8/8/8/8/8/4K3 w K - 0 1",
        "4k3/8/8/8/8/8/8/4K2R w KK - 0 1",
        "4k3/8/8/8/8/8/8/4K2R w X - 0 1",
        "4k3/8/8/8/8/8/8/4K3 w - a3 0 1",
        "4k3/8/8/8/8/8/8/4K3 w - a6 0 1",
        "4k3/8/8/8/8/8/8/P3K3 w - - 0 1",
        "4k3/8/8/8/8/8/8/4K3 w - - -1 1",
        "4k3/8/8/8/8/8/8/4K3 w - - 0 2147483647",
        "4k3/8/8/8/8/8/8/4K3 w - - 0 1 go depth 1",
        "4k3/8/8/8/8/8/4K3/8 b - - 0 0",
        "4k3/8/8/8/8/8/3K4/4R3 w - - 0 1",
        "8/8/8/8/8/8/4k3/4K3 w - - 0 1",
    };
    for (auto fen : invalid) {
        expect(!StockfishFenLegal(fen), "reject invalid FEN");
        expect(StockfishLegalMoves(fen, moves, 256) == 0, "invalid FEN has no moves");
        expect(!StockfishInCheck(fen), "invalid FEN check query");
    }
    const char *afterE4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1";
    expect(StockfishFenLegal(afterE4), "EP target without available capture");
    const char *ep = "4k3/8/8/3pP3/8/8/8/4K3 w - d6 0 3";
    int count = StockfishLegalMoves(ep, moves, 256);
    bool haveEP = false;
    for (int i = 0; i < count; ++i) haveEP |= std::string(moves + i * 6) == "e5d6";
    expect(haveEP, "legal en passant");
    const char *mate = "7k/6Q1/5K2/8/8/8/8/8 b - - 0 1";
    expect(StockfishFenLegal(mate) && StockfishInCheck(mate), "mate check");
    expect(StockfishLegalMoves(mate, moves, 256) == 0, "mate no legal moves");
    const char *stalemate = "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1";
    expect(StockfishFenLegal(stalemate) && !StockfishInCheck(stalemate), "stalemate not check");
    expect(StockfishLegalMoves(stalemate, moves, 256) == 0, "stalemate no legal moves");
    std::cout << checks << " engine regression checks passed\n";
}
'''
    with tempfile.TemporaryDirectory(prefix="chess-engine-test-") as directory:
        temporary = Path(directory)
        source = temporary / "engine_regression.cpp"
        source.write_text(
            prelude + helpers + '\nextern "C" bool StockfishFenLegal' + exports
            + '\nnamespace Stockfish { std::string UCIEngine::square' + serialization + "}\n" + tests,
            encoding="utf-8",
        )
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        flags = ["-std=c++17", "-O1", "-g", "-ffunction-sections", "-fdata-sections",
                 "-DIS_64BIT", "-DUSE_POPCNT", "-mpopcnt", "-I", str(stockfish)]
        objects = []
        for unit in [source, stockfish / "position.cpp", stockfish / "movegen.cpp", stockfish / "bitboard.cpp"]:
            obj = temporary / (unit.stem + ".o")
            command = compiler + flags
            if unit == source:
                command += ["-Wall", "-Wextra", "-Werror"]
            subprocess.run(command + ["-c", str(unit), "-o", str(obj)], check=True)
            objects.append(str(obj))
        executable = temporary / "engine_regression"
        subprocess.run(compiler + objects + ["-Wl,--gc-sections", "-pthread", "-o", str(executable)], check=True)
        subprocess.run([str(executable)], check=True, timeout=20)


if __name__ == "__main__":
    main()
