#!/usr/bin/env python3
"""s7_model.py - host-side reference model for M3 (S7 compiled native AI).

Mirrors src/ai.mac and S7-enemy.md:
  - Multi-mode FIND_TARGET:
      mode 0 (Hunt):      whole map (range = 32767)
      mode 1 (Guard):     <= fireDistance << 8 of shooter
      mode 2 (AreaGuard): <= 2 * (fireDistance << 8) of U_ORIGIN
    Mega Drive list-order unit tie-break; structures scored by
    (priorityBuild + priorityTarget) // d_squares.
  - UNIT_SEEN_BY_HOUSE ($023260):
      sets U_SEEN |= (1 << player), wakes HF_ACTIVE on both houses,
      flips ACT_AMBUSH -> ACT_HUNT.
  - AreaGuard leash: drops target and walks back to U_ORIGIN when
    packed_dist(pos, origin) > 2 * fireRange.
  - Retaliation (UNIT_DAMAGE):
      Ambush hit -> Attack; byScenario Guard hit -> Hunt;
      Hunt unit with out-of-range unit target -> retarget cause.
"""

ACT_ATTACK = 0
ACT_MOVE = 1
ACT_RETREAT = 2
ACT_GUARD = 3
ACT_AREAGUARD = 4
ACT_STOP = 7
ACT_AMBUSH = 8
ACT_HUNT = 11

HF_HUMAN = 2
HF_FULLATK = 4
HF_ACTIVE = 8
UF_SCEN = 0o1000


def packed_dist(dx, dy):
    a, b = abs(dx), abs(dy)
    if a < b:
        a, b = b, a
    return a + (b >> 1)


def areaguard_in_leash(px, py, origin_sq, fire_distance, stride=64):
    """src/ai.mac always stores U_ORIGIN in 64-stride (y*64 + x) and tests tile center (| 128)."""
    ox = ((origin_sq & (stride - 1)) << 8) | 128
    oy = ((origin_sq >> (6 if stride == 64 else 5)) << 8) | 128
    return packed_dist(px - ox, py - oy) <= (fire_distance << 9)


def retaliation(action, by_scenario, current_targ, dist_to_targ, fire_distance,
                can_hit_cause=True):
    """Predict (new_action, new_target_is_cause) for a damaged computer unit.
    Matches src/combat.mac UNIT_DAMAGE: anti-air check; structure target
    (bit 15 set -> BMI UD_RETG) always retargets cause."""
    if not can_hit_cause:
        return action, False
    if current_targ == 0:
        if action == ACT_AMBUSH:
            return ACT_ATTACK, True
        if action == ACT_GUARD:
            return (ACT_HUNT if by_scenario else ACT_ATTACK), True
        return action, True
    if current_targ & 0x8000:                 # structure target -> always retarget cause
        return action, True
    if current_targ > 0 and action == ACT_HUNT:
        if dist_to_targ >= (fire_distance << 8):
            return ACT_HUNT, True
    return action, False


def ambush_wake_on_sight(action, seen_mask, player_house):
    """Predict (new_action, new_seen_mask, woke_houses) on UNIT_SEEN_BY_HOUSE."""
    bit = 1 << player_house
    if seen_mask & bit:
        return action, seen_mask, False
    new_seen = seen_mask | bit
    new_act = ACT_HUNT if action == ACT_AMBUSH else action
    return new_act, new_seen, True
