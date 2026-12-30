# BradLumberjackV1

A Mineflayer lumberjack bot for the daylight shift. It wanders the area around spawn,
chops trees, replants saplings, heads home before nightfall (or in a thunderstorm),
stores its haul in the nearest chest, and sleeps through the night.

## Behavior

- **Daytime wandering**
  - Chats a greeting after the first login/spawn and again when leaving bed in the morning.
  - Responds to chat when addressed by name/alias or whispered to, replying with varying
    jibberish phrases (e.g. `erkin-berkin`, `flible-flable`, `biblydidly!`).
  - Picks surface-only targets within 200 blocks of spawn/bed, avoiding water and tunnels.
  - Uses `mineflayer-pathfinder` with digging, pillaring, and parkour disabled, while
    letting the pathfinder handle wooden doors directly (`canOpenDoors` plus wooden door
    IDs in its `openable` set, so it opens them through its own `useOne` interactions).
    Movement planning is patched so open doors are treated as passable and closed doors
    expose a usable doorway instead of being permanently solid. If the bot ever stalls
    next to or inside a wooden doorway (for example, clipping the swung-open door leaf
    when approaching off-center), navigation reads the door's `facing`/`hinge`, opens it
    if closed, aligns to the clear side of the doorway, steps through cleanly, closes it
    behind itself, and resumes pathfinding. Auto-closing doors only closes doors behind
    the bot relative to its navigation target so it does not shut doors in front of
    itself. Fence gates are removed from the openable set, added to the avoid list, and
    never opened or walked through.
  - Runs away from creepers (sprinting/jumping, staying out of water and away from gates)
    until no creeper is within 18 blocks for a few seconds, then resumes wandering.
  - Escapes back toward daylight/land if it ends up underground or in water.
- **Lumberjacking**
  - Finds nearby surface logs within reach of the ground (rejecting underground logs,
    logs over water, and floating high-canopy remnants more than 5 blocks above the
    surface).
  - Scans connected logs and filters logs/leaves to blocks reachable from nearby
    standable ground without pillaring, scanning leaves bottom-up so lower canopy
    leaves are harvested first.
  - Chops reachable logs (bottom/nearest first) with an axe when available, bails out
    early on consecutive unreachable logs or leaves, skips drop/leaf loops if 0 logs
    were chopped, and puts any unchopped/floating logs of the tree on a 10-minute
    cooldown so it moves on to fresh trees instead of stalling under tall canopies.
  - Collects nearby reachable wood/sapling item drops (using a tight pickup goal range,
    ignoring water/high-canopy drops, and cooling down any drop still present after an
    attempt so blocked drops cannot cause tight loops).
  - Immediately looks for lit, open, reachable dirt/grass/podzol/etc. spots and plants
    held saplings there (checks light level and air clearance so they can grow).
    Spot search scans exposed surface columns outward from the bot (skipping the spawn
    exclusion zone directly) so subsurface dirt near spawn cannot crowd out outer grow
    spots. Placements keep at least 4 blocks of spacing from existing saplings/trunks
    and each other so trees grow separately, and stay at least 18 blocks away from
    spawn/bed so the grove does not crowd the doorway.
- **Return & sleep**
  - Starts returning 600 ticks (30 seconds) before sunset (`timeOfDay >= 11400`) or during
    a thunderstorm (`isRaining && thunderState > 0`).
  - Chats that it is done working, walks to the spawn/home area, then uses the nearest
    chest to spawn: deposits everything (retrying navigation if needed), logs the deposit,
    and chats the chest's aggregated item counts.
  - Walks inside to the nearest bed to spawn (retrying while waiting for the sleep window
    if not yet inside next to the bed, so it does not stand outside the door after
    sunset). As the last step right before sleeping (including on hide-mode sleep
    retries), deposits any remaining held items in the chest.
  - Sleeps through the night; first thing on waking in the morning (and on daytime
    startup if holding leftover non-sapling items), deposits any held items in the
    nearest chest before chatting that it is heading back out.
- **Hide**
  - When ambient light is too low for zombies but sleeping is not permitted (e.g. rainy
    daytime or after a failed sleep attempt), walks to the indoor home anchor (nearest
    bed/chest to spawn, falling back to spawn) and waits there until the weather clears
    or sleep/return is possible.
- **Resilience**
  - Reconnects after disconnect and persists its confirmed respawn point, bed, and home
    chest across restarts in `AI/BradLumberjackV1_state.json` (keyed by server/account).
    "Spawn" tracks the bot's actual **respawn** point (updated whenever the bot respawns
    after death or sleeps/wakes at its bed, rather than latching onto wherever it last
    logged out). Bed/chest discovery anchors the chest to the bed, penalizes different
    elevations so underground beds/chests are not picked over same-floor home blocks,
    preserves saved coordinates while home chunks are unloaded, and cools down occupied
    or unreachable unconfirmed beds/chests. Handles death/respawn, `spawnReset`,
    interrupted navigation, unreachable targets, and failed sleep attempts with
    cooldowns/fallbacks instead of tight loops.

## Design

- Single-file Python script using the `javascript` bridge with Mineflayer,
  `mineflayer-pathfinder`, and `vec3`.
- JavaScript helper functions are created once with `globalThis.eval` and return JSON
  strings, keeping Mineflayer objects (pathfinder goals, entity scans, chest/dig/sleep
  promises) on the Node side.
- Pathfinder door setup patches `Movements.getBlock` for door orientation/open state,
  wraps `bot.activateBlock` to wait for the door's state change before re-planning, and
  presents open doors as shape-less to path waypoint processing. When navigation stalls
  at a wooden doorway (clipping an open leaf or stuck inside a closed door block), a
  targeted doorway-passthrough helper aligns to the clear side computed from the door's
  `facing`/`hinge` properties, steps through, closes the door behind the bot, and
  resumes pathfinding. `close_opened_doors` checks the navigation target direction so it
  only closes doors behind the bot.
- Chest deposits read live player slots from the open container (`container.items()`)
  instead of stale `bot.inventory.items()`, avoiding duplicate-pass slot errors.
- Chat responses use Mineflayer `chat`/`whisper` events, matching the bot's username
  and a small alias list as whole words, ignoring its own messages, and choosing a
  jibberish reply that has not been used in the last few responses.
- A small state loop switches between `WANDER`, `RETURN`, `HIDE`, and sleep handling.
  Blocking actions poll abort conditions so creepers, nightfall, storms, darkness, death,
  and disconnects interrupt work promptly.
- Append-only logging with millisecond timestamps goes to
  `AI/Logs/BradLumberjackV1.txt`: environment/time, navigation results (with repeated
  `partial` path updates throttled), door actions, creeper encounters, tree/dig/pickup/replant
  outcomes, inventory snapshots, chest contents, and sleep/hide reasons.

## Run

Requires Node packages `mineflayer`, `mineflayer-pathfinder`, and `vec3` available to the
Python `javascript` bridge (same setup as the other bots).

```powershell
python AI/BradLumberjackV1.py
```
