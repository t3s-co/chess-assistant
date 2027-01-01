"""Portable regression tests for live team selection. Run with Python 3 in WSL."""

import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile


def body(source, signature):
    start = source.index("{", source.index(signature))
    depth, cursor = 1, start + 1
    while depth:
        depth += (source[cursor] == "{") - (source[cursor] == "}")
        cursor += 1
    return source[start + 1:cursor - 1]


def function(source, name):
    match = re.search(r"static [\w *]+ " + name + r"\([^;{}]*\)\s*\{", source)
    if match is None:
        raise AssertionError(f"missing production function: {name}")
    return source[match.start():match.end()] + body(source, match.group()) + "}"


def main():
    source = (Path(__file__).resolve().parents[1] / "Tweak.xm").read_text(encoding="utf-8")
    callback = body(source, "- (void)teamSeg:(UISegmentedControl *)s")
    callback = callback.replace("s.selectedSegmentIndex", "selection").replace("[self populate]", "populate()")
    callback = callback.replace("nil", "nullptr")
    invalidation = body(source, "static void invalidateSuggestions(void) {").replace("nil", "nullptr")
    refresh = body(source, "static void refreshAssistance(void) {")
    refresh = refresh.replace("NSString *fen = [gObservedFen copy]", "auto *fen = gObservedFen")
    refresh = refresh.replace("fen.length", "fen && fen->length").replace("nil", "nullptr").replace('@"..."', '"..."')
    selectors = "\n".join(function(source, name) for name in (
        "assistanceColorForSide", "shouldAssistSide", "evalForColor", "evalToWinPct"))
    result = body(source, "static void applyEngineResult(").split("NSString *evalStr", 1)[0]
    setter = body(source, "static void setMyColor(")
    setter = "\n".join(line for line in setter.splitlines() if "dbg(" not in line)
    reassert = body(source, "static void reassertArrow(UIView *board) {")
    reassert = reassert.replace("gCurrentArrows.count", "gCurrentArrows.size()")
    reassert = reassert.replace("gArrowLayers.count", "gArrowLayers.size()")
    reassert = reassert.replace("for (CALayer *layer in gArrowLayers)", "for (auto *layer : gArrowLayers)")
    reassert = reassert.replace("board.window", "board->window").replace("board.layer", "board->layer")
    reassert = reassert.replace("layer.superlayer", "layer->superlayer")
    prelude = r'''
#include <cstdlib>
#include <cmath>
#include <iostream>
#include <vector>
using NSInteger = int;
using BOOL = bool;
constexpr bool NO = false;
constexpr bool YES = true;
static int token;
static void *gBoardView = &token, *gDrawBoard = &token, *gBotBoard = &token;
static void *gPuzzleBoard = &token, *gOnlineDrawBoard = &token, *gOnlineGame = &token;
static void *gBotSeen = &token, *gOnlineSeen = &token;
static void *gPendingFen = &token, *gLastFen = &token;
static void *gLastAutoPlayed = &token, *gColorBoard = nullptr, *gColorGame = nullptr;
static int gMyColor = 0, gTeamPref = -1;
static int gEvalColor = 0, gBarMateWhite = 0;
static double gLastEval = 0, gBarWhiteEval = 0;
static bool gBarIsMate = false;
static unsigned gFetchID = 0, gPositionRevision = 0;
static bool gFetching = true, gHasEval = true, gBarHave = true;
static int saved = 0, populated = 0, cleared = 0, barRemoved = 0, fetched = 0, buttonUpdated = 0;
struct Fen { int length; };
static Fen position{50};
static Fen *gObservedFen = &position;
static void savePrefs() { ++saved; }
static void populate() { ++populated; }
static void clearArrow() { ++cleared; }
static void removeEvalBar() { ++barRemoved; }
static void resetAccuracy() {}
static void fetchMove(Fen *fen) { if (fen == &position) ++fetched; }
static void updateFloatBtn(const char *) { ++buttonUpdated; }
struct Layer { Layer *superlayer = nullptr; };
struct Board { bool window; Layer *layer; };
static std::vector<int> gCurrentArrows{1};
static std::vector<Layer *> gArrowLayers;
static bool gArrowFlipped = false;
static int redrawn = 0;
static void drawArrowsCore(Board *board, bool) {
    ++redrawn;
    for (auto *layer : gArrowLayers) layer->superlayer = board->layer;
}
static int checks = 0;
static void expect(bool passed, const char *message) {
    ++checks;
    if (!passed) { std::cerr << message << std::endl; std::exit(1); }
}
'''
    tests = r'''
int main() {
    int changes = 0;
    for (int original : {0, 1}) {
        gMyColor = original;
        for (int selection : {0, 2, 1, 0, 3, 0}) {
            gFetching = gHasEval = gBarHave = true;
            gPendingFen = gLastFen = &token;
            teamSeg(selection);
            ++changes;
            expect(gTeamPref == selection - 1, "selection sets the preference");
            expect(gBoardView && gDrawBoard && gBotBoard && gPuzzleBoard &&
                   gOnlineDrawBoard && gOnlineGame && gBotSeen && gOnlineSeen,
                   "switching assistance must retain the live board/game references");
            expect(gMyColor == original, "switching assistance retains the original player colour");
            expect(saved == changes && populated == changes && fetched == changes && buttonUpdated == changes,
                   "preference is saved and assistance immediately refreshed");
            expect(gFetchID == unsigned(changes) && gPositionRevision == unsigned(changes),
                   "old callbacks are invalidated");
            expect(!gFetching && !gPendingFen && !gLastFen, "same position can be requested again");
            expect(!gHasEval && !gBarHave && cleared == changes && barRemoved == changes,
                   "previous assistance presentation is cleared");
            for (int side : {0, 1}) {
                int expected = selection == 3 ? side : (selection == 0 ? original : selection - 1);
                expect(assistanceColorForSide(side) == expected, "score perspective follows selection");
                expect(shouldAssistSide(side) == (side == expected), "only selected side receives moves");
                applyScore(false, 0, 1.5, expected);
                expect(gHasEval && gBarHave && gEvalColor == expected, "scores and bar stay available");
                expect(gLastEval == (expected == 1 ? -1.5 : 1.5), "score sign follows selected colour");
                expect(gBarWhiteEval == 1.5, "bar position keeps White perspective");
                expect((evalToWinPct(gLastEval, NO, 0) > 50) == (expected == 0),
                       "percentage follows the same selected perspective");
                applyScore(true, 3, 0, expected);
                expect(gLastEval == (expected == 1 ? -999 : 999) && gBarMateWhite == 3,
                       "mate score follows selected colour and bar keeps White mate");
            }
            expect(!shouldAssistSide(-1) && !shouldAssistSide(2), "invalid sides receive no moves");
        }
    }
    for (int forced : {0, 1, 2}) {
        gTeamPref = forced;
        gColorBoard = nullptr;
        setMyColor(0, &token, false);
        expect(gMyColor == 0, "detected player colour remains separate from preference");
        setMyColor(1, &token, false);
        expect(gMyColor == 0, "flipping the board preserves the original player colour");
        setMyColor(1, &token, true);
        expect(gMyColor == 1, "authoritative player colour replaces fallback");
        setMyColor(9, &token, true);
        expect(gMyColor == 1, "invalid player colour is ignored");
    }
    int secondBoard;
    setMyColor(0, &secondBoard, false);
    expect(gMyColor == 0, "new board detects its own original player colour");
    int secondGame;
    gOnlineGame = &secondGame;
    setMyColor(1, &secondBoard, false);
    expect(gMyColor == 1, "new game on the same board detects its original player colour");
    gObservedFen = nullptr;
    int previousFetches = fetched;
    refreshAssistance();
    expect(fetched == previousFetches, "empty position does not start a search");
    Layer parent, shape{&parent}, label{&parent};
    Board board{true, &parent};
    gArrowLayers = {&shape, &label};
    reassertArrow(&board);
    expect(redrawn == 0, "attached arrows and scores do not redraw");
    label.superlayer = nullptr;
    reassertArrow(&board);
    expect(redrawn == 1 && shape.superlayer == &parent && label.superlayer == &parent,
           "detached score label is restored even when the first arrow shape remains attached");
    shape.superlayer = nullptr;
    reassertArrow(&board);
    expect(redrawn == 2 && shape.superlayer == &parent, "detached arrow shape is restored");
    gArrowLayers.clear();
    reassertArrow(&board);
    expect(redrawn == 3, "missing layers are redrawn");
    reassertArrow(nullptr);
    expect(redrawn == 3, "missing board does not redraw");
    board.window = false;
    reassertArrow(&board);
    expect(redrawn == 3, "offscreen board does not redraw");
    board.window = true;
    gCurrentArrows.clear();
    reassertArrow(&board);
    expect(redrawn == 3, "empty suggestions do not redraw");
    std::cout << checks << " team regression checks passed" << std::endl;
}
'''
    with tempfile.TemporaryDirectory(prefix="chess-team-test-") as directory:
        temporary = Path(directory)
        cpp = temporary / "team_regression.cpp"
        cpp.write_text(prelude + "\nstatic void invalidateSuggestions() {" + invalidation
                       + "}\nstatic void refreshAssistance() {" + refresh + "}\n"
                       + selectors + "\nstatic void applyScore(bool isMate, int mateIn, double rawEval, int displayColor) {"
                       + result + "}\nstatic void setMyColor(int c, void *board, bool authoritative) {" + setter
                       + "}\nstatic void reassertArrow(Board *board) {" + reassert
                       + "}\nstatic void teamSeg(int selection) {" + callback + "}\n"
                       + tests, encoding="utf-8")
        executable = temporary / "team_regression"
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        subprocess.run(compiler + ["-std=c++17", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(executable)], check=True)
        subprocess.run([str(executable)], check=True, timeout=10)


if __name__ == "__main__":
    main()
