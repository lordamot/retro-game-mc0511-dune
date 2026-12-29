"""s5_model.py - host transcription of the S5 money loop (battle slice).

Mirrors src/economy.mac so verify_build can cross-check the machine:
  * refine is deterministic for the player (7 credits a spice): step =
    min((3*ratio + $50)>>8, amount), at least 1 while loaded; ratio =
    hp*256/typehp with the math_div_shl8 halving; credits capped by storage.
  * harvest adds random&1 (cap 100) and 1 call in 32 takes a spice step
    (thick 9 -> spice 8 -> sand 0); checked by invariants (the RNG stream is
    seeded by human timing, so the exact harvest sequence is not predicted).
"""

REF_HP = 900
HARV_CAP = 100


def div_shl8(b, a):
    """b*256/a, halving both (round up) while b*256 overflows a word."""
    if a == 0:
        return 0xFFFF
    while b > 255:
        b = (b + 1) >> 1
        a = (a + 1) >> 1
    return (b * 256) // a


def refine_step(amount, hp=REF_HP, typehp=REF_HP, per=7):
    """One refine call -> (step, paid, new_amount)."""
    if amount == 0:
        return 0, 0, 0
    ratio = div_shl8(hp, typehp)
    step = (3 * ratio + 0x50) >> 8
    step = min(step, amount)
    step = max(step, 1)
    return step, per * step, amount - step


def refine_sequence(amount, storage, hp=REF_HP, typehp=REF_HP, per=7):
    """Deterministic unload: list of (amount_before, credits_cumulative)."""
    credits = 0
    out = [(amount, 0)]
    while amount > 0:
        step, paid, amount = refine_step(amount, hp, typehp, per)
        credits = min(credits + paid, storage)
        out.append((amount, credits))
    return out


def spice_take(lt):
    """map_change_spice(-1): landscape after taking a step (None = no change)."""
    return {9: 8, 8: 0}.get(lt)


def harvest_invariants(amounts):
    """Each harvest increases the load by 0 or 1, never past 100."""
    for a, b in zip(amounts, amounts[1:]):
        if b - a not in (0, 1) or b > HARV_CAP:
            return False
    return True


def mul_shr8(a, b):
    """Cartridge math_mul_shr8: (a * b + 0x50) >> 8."""
    return (a * b + 0x50) >> 8


def house_power(structs):
    """S5 house_calc_power over [(powerUsage, hp, type_hp), ...].

    Returns (powerProduction, powerUsage).
    """
    prod = usage = 0
    for pu, hp, thp in structs:
        if pu >= 0:
            usage += pu
        elif hp >= thp:
            prod += -pu
        else:
            ratio = max(128, min(255, div_shl8(hp, thp)))
            prod += mul_shr8(-pu, ratio)
    return prod, usage


def power_hp_max(prod, usage, type_hp):
    """S5 house_power_to_health hitpointsMax for a structure."""
    if usage == 0 or prod >= usage:
        return type_hp
    ratio = div_shl8(prod, usage)
    return max(mul_shr8(ratio, type_hp), type_hp >> 1)


def power_decay_damage(hp, hp_max):
    """S5 over-max damage applied per 900-tick pass (0 when hp <= hp_max)."""
    if hp <= hp_max:
        return 0
    return ((hp - hp_max) >> 3) + 1
