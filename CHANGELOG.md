# Changelog

## Unreleased: a kitchen robot with a memory (24 December 2026)

**Look at this first**: start the app and open <http://127.0.0.1:8000/robot>. Hide the milk, then send the robot. It needs no AI model.

**New**
- A simulated robot that keeps a probability for where each of 16 items is. It grows less sure as time passes, learns from looking somewhere and finding nothing, and works out each item's usual places and how often it moves.
- `/robot` page: hide things, let hours pass, fetch everything for a recipe, and see what the robot believes at each step.
- `frudge robot-eval`: compares it with three simpler robots.
- README reorganised so that starting comes first; design notes moved to `docs/details.md`.

**Results**: items found in time, in 50 simulated kitchens that weren't used while building it, 120 requests each

| Condition | No memory | Last seen | Best simple rules | Memory |
|---|---|---|---|---|
| 45 s per item | 43.4% | 48.4% | 72.9% | **86.2%** |
| 30 s | 28.7% | 34.9% | 64.7% | **77.4%** |
| 60 s | 50.5% | 58.9% | 78.7% | **90.6%** |
| People move things 4x more | 42.9% | 47.4% | 68.4% | **80.4%** |
| 4x less | 43.3% | 49.2% | 76.5% | **89.7%** |

The fair comparison is with the simple rules: 12 to 13 points better. The gap to "no memory" is larger but easier to win.

**How it was tested**
- 202 tests pass. One checks that every robot faces exactly the same kitchen, and another that hiding an item changes nothing in the robot's memory.
- As a check for leaks, a robot told people's true habits did better still (92.9% against 84.5% in the same 30 kitchens), as it should.

**What this doesn't show**
- The kitchens, habits and timings are invented. No real robot or real household data is involved.
- Items can only be in one of 12 known places, and the robot is told how often it overlooks things (15%).
- The robot doesn't yet use your real Frudge inventory.
