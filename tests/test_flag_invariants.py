"""M5-audit guard tests: invariants of the shown flag numbers.

1. Property-style cross-check: seeded random tenders (multi-notice İKNs, own-lot esas, kalem shape, zero/missing/
   doubtful/other-currency money, odd bid counts, a year of dates) are flagged by the real pipeline, then
   ihale.audit (scripts/audit_flags.py) re-derives every shown number independently. Any disagreement fails.
2. Named invariants, each on a minimal case.
The audit's findings (rule B, zero bedel, doubtful ratios scoring) were fixed 2026-11-27; their tests are below.
"""
import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from ihale import config, pipeline
from ihale.flags import compute_flags
from ihale.model import Money
from ihale.store import Store, StoredRecord
from ihale import audit as audit_flags
from rec_helpers import money, rec

MISMATCH_KEYS = ("tek_teklif", "diger_teklifler_elendi", "diger_teklifler_elendi_number", "bedel_orani_value",
                 "bedel_orani_flag", "bedel_orani_text", "bedel_orani_text_scope", "tekrarlayan_flag",
                 "tekrarlayan_number", "repeat_suffix_ikn", "ratio_from_zero_or_missing", "currency_scored",
                 "gecerli_gt_toplam", "doubtful_ratio_scored")
IDARES = ["ANTALYA İL SAĞLIK MÜDÜRLÜĞÜ", "KONYA BÜYÜKŞEHİR BELEDİYESİ", "DEVLET MALZEME OFİSİ"]
FIRMS = [f"Firma {c} Limited Şirketi" for c in "ABCDE"]


def random_records(seed: int) -> dict:
    rnd = random.Random(seed)
    start = date(2025, 11, 1)
    days = sorted({start + timedelta(days=rnd.randrange(0, 400)) for _ in range(8)})
    out: dict = {}
    for n in range(rnd.randint(25, 45)):                     # tenders
        ikn = f"2026/{1000 + n}"
        d = rnd.choice(days)
        t = rnd.choice(["mal", "hizmet"])
        idare = rnd.choice(IDARES)
        ym = rnd.choice([1000.0, 5000.0, 20_000.0, 0.0, None])
        shape = rnd.choice(["single", "lots_own_esas", "lots_own_ym", "kalem", "ikn_sum"])
        notices = 1 if shape == "single" else rnd.randint(2, 5)
        toplam = rnd.choice([5, 9, 12]) if shape == "kalem" else rnd.choice([1, 1, 2, 3, 5, 9, None])
        for k in range(notices):
            esas = None
            if shape == "lots_own_esas" and ym:
                esas = ym / notices
            elif shape == "kalem":
                esas = ym
            if shape == "lots_own_ym" and ym:
                ym_k = ym * rnd.choice([0.3, 0.5, 1.0, 2.0])      # each notice prints its own YM (rule B)
            else:
                ym_k = ym
            est = esas or ym_k or 1000.0
            bedel = rnd.choice([est * rnd.uniform(0.02, 1.3), est * 0.98, est, est * rnd.uniform(1.6, 30), 0.0, None])
            if shape == "kalem" and rnd.random() < 0.7:
                bedel = est * rnd.uniform(0.01, 0.05)        # per-supplier share of a whole-tender YM
            r = rec(0, day=d, type_=t, ikn=ikn, idare=idare, yuklenici=rnd.choice(FIRMS),
                    bedel=None if bedel is None else round(bedel, 2), maliyet=ym_k, esas=esas, toplam=toplam,
                    gecerli=None if toplam is None else rnd.randint(1, toplam))
            if esas is not None:
                r.confidence["esas_kisim_yaklasik_maliyet"] = 1.0
            if rnd.random() < 0.08:
                r.sozlesme_bedeli = Money(r.sozlesme_bedeli.kurus, "EUR") if r.sozlesme_bedeli else None
            if rnd.random() < 0.08:
                r.confidence[rnd.choice(["yaklasik_maliyet", "sozlesme_bedeli", "toplam_teklif", "yuklenici"])] = 0.4
            out.setdefault((d, t), []).append(r)
    for recs in out.values():
        for i, r in enumerate(recs, 1):
            r.seq = i
    return out


@pytest.mark.parametrize("seed", range(12))
def test_independent_checker_agrees_with_pipeline_on_random_tenders(seed):
    for (d, t), recs in random_records(seed).items():
        Store().replace_day(d, t, recs)
    pipeline.flag_all()
    res = audit_flags.audit(audit_flags.load(config.db_path()))
    bad = {k: v[:3] for k, v in res["findings"].items() if k in MISMATCH_KEYS}
    assert not bad, bad


def run(*recs):
    out = compute_flags([StoredRecord(id=i + 1, record=r) for i, r in enumerate(recs)])
    return [out[i + 1] for i in range(len(recs))]


def codes(a):
    return {f["code"] for f in a.flags}


def test_ratio_uses_the_matched_estimate_and_bedel():
    (a,) = run(rec(1, bedel=98.0, maliyet=100.0))
    assert a.indicators["bedel_orani"] == 0.98
    own = [rec(i, ikn="2026/5", bedel=b, maliyet=1000.0, esas=e, yuklenici=f"F{i}") for i, (b, e) in
           enumerate([(99.0, 100.0), (50.0, 400.0)], 1)]
    for r in own:
        r.confidence["esas_kisim_yaklasik_maliyet"] = 1.0
    x, y = run(*own)
    assert x.indicators["bedel_orani"] == 0.99 and y.indicators["bedel_orani"] == 0.125


@pytest.mark.parametrize("kw", [dict(maliyet=0.0), dict(maliyet=None), dict(bedel=None),
                                dict(conf={"yaklasik_maliyet": 0.4}), dict(conf={"sozlesme_bedeli": 0.4})])
def test_no_ratio_from_zero_missing_or_doubtful_values(kw):
    (a,) = run(rec(1, **{"bedel": 99.0, "maliyet": 100.0, **kw}))
    assert a.indicators["bedel_orani"] is None and "bedel_orani" not in codes(a)


def test_no_ratio_across_currencies():
    r = rec(1, bedel=99.0, maliyet=100.0)
    r.sozlesme_bedeli = money(99.0, "EUR")
    (a,) = run(r)
    assert a.indicators["bedel_orani"] is None and "bedel_orani" not in a.score_parts


def test_repeat_win_counts_ikns_not_notices():
    d = date(2026, 11, 18)
    # one supplier, one idare: 3 kalem/lot notices of ONE İKN + 1 other İKN = 2 wins, below the cut of 3
    same = [rec(i, day=d, ikn="2026/50", bedel=10.0 * i) for i in (1, 2, 3)] + [rec(4, day=d, ikn="2026/51")]
    assert all("tekrarlayan_yuklenici" not in codes(a) for a in run(*same))
    three = same + [rec(5, day=d, ikn="2026/52")]
    shown = [f for a in run(*three) for f in a.flags if f["code"] == "tekrarlayan_yuklenici"]
    assert shown and {f["value"] for f in shown} == {3}


def test_single_bid_flags_follow_printed_counts_only():
    t, e, none, odd = run(rec(1, ikn="2026/61", toplam=1, gecerli=1), rec(2, ikn="2026/62", toplam=4, gecerli=1),
                          rec(3, ikn="2026/63", toplam=4, gecerli=2), rec(4, ikn="2026/64", toplam=None, gecerli=1))
    assert codes(t) >= {"tek_teklif"} and "diger_teklifler_elendi" not in codes(t)
    assert "diger_teklifler_elendi" in codes(e) and next(f for f in e.flags if f["code"] == "diger_teklifler_elendi")["value"] == 4
    assert not codes(none) & {"tek_teklif", "diger_teklifler_elendi"}
    assert not codes(odd) & {"tek_teklif", "diger_teklifler_elendi"}       # unread count -> nothing claimed


def test_shown_percent_is_the_floored_ratio():
    (a,) = run(rec(1, bedel=99.99, maliyet=100.0))
    assert a.flags[0]["text"].endswith("%99'u")
    (b,) = run(rec(1, bedel=100.06, maliyet=100.0))
    assert "(%100,06)" in b.flags[0]["text"]


# ---------------------------------------------------------------- M5-audit fixes (2026-11-27)
def test_differing_yms_in_one_ikn_compare_own_bedel_with_own_ym():
    lots = [rec(i, ikn="2026/70", bedel=b, maliyet=m, yuklenici=f"F{i}") for i, (b, m) in
            enumerate([(17_500.0, 20_764.5), (17_500.0, 17_816.1), (16_300.0, 17_816.1)], 1)]
    res = run(*lots)
    assert [round(a.indicators["bedel_orani"], 3) for a in res] == [0.843, 0.982, 0.915]
    assert ["bedel_orani" in codes(a) for a in res] == [False, True, False]



def test_differing_yms_are_never_read_as_kalem():
    # own ratio .243 with 7 bids and no esas would look kalem-shaped, but each notice prints its own YM
    lots = [rec(i, ikn="2026/71", bedel=b, maliyet=m, yuklenici=f"F{i}", toplam=7, gecerli=7) for i, (b, m) in
            enumerate([(15_800.0, 65_060.0), (56_256.0, 59_052.0)], 1)]
    a, b = run(*lots)
    assert a.indicators["bedel_orani_not_comparable"] is False and round(a.indicators["bedel_orani"], 3) == 0.243
    assert b.indicators["bedel_orani_ikn_sum"] is False and "bedel_orani" not in codes(a)


def test_zero_bedel_gives_no_ratio():
    (a,) = run(rec(1, bedel=0.0, maliyet=100.0))
    assert a.indicators["bedel_orani"] is None and "bedel_orani" not in codes(a)
    assert {"field": "sozlesme_bedeli", "reason": "sözleşme bedeli 0 yazılmış; oran hesaplanamaz"} in a.unreadable


def test_zero_inside_an_ikn_sum_makes_the_ikn_not_computable():
    res = run(rec(1, ikn="2026/72", bedel=0.0, maliyet=100.0, yuklenici="A"),
              rec(2, ikn="2026/72", bedel=99.0, maliyet=100.0, yuklenici="B"))
    assert all(a.indicators["bedel_orani"] is None and "bedel_orani" not in codes(a) for a in res)


@pytest.mark.parametrize("bedel", [151.0, 2700.0, 999.0])      # large, large, typo (x10 within 1%)
def test_doubtful_ratios_are_shown_but_not_scored(bedel):
    from ihale.flags import compute_flags_full
    others = [rec(i, ikn=f"2026/8{i}", bedel=98.0, maliyet=100.0, idare=f"İDARE {i}") for i in range(2, 8)]
    recs = [rec(1, ikn="2026/80", bedel=bedel, maliyet=100.0, toplam=1, gecerli=1)] + others
    res, rates = compute_flags_full([StoredRecord(id=i + 1, record=r) for i, r in enumerate(recs)])
    a = res[1]
    flag = next(f for f in a.flags if f["code"] == "bedel_orani")
    note = {"large": "kaynağı kontrol edin", "typo": "10'un katı"}[flag["source_check"]]
    assert note in flag["text"]
    assert "bedel_orani" not in [p["code"] for p in a.score_parts]
    assert "bedel_orani" not in a.computable                              # out of the p denominator
    assert a.indicators["bedel_orani"] == bedel / 100                     # the printed figures still shown
    # out of the peer pools: the pool value of the doubtful record is None, a normal one keeps its ratio
    from ihale import flags as F
    s1, s2 = StoredRecord(id=1, record=recs[0]), StoredRecord(id=2, record=recs[1])
    assert F._ratio(recs[0], [s1]) is None and F._ratio(recs[1], [s2]) == 0.98


def test_suffixed_ikns_of_one_tender_count_once_as_a_repeat_win():
    # 2026/1800247-3, -4, -5: one tender, three contract notices, same idare and supplier -> one win, no flag
    d = date(2026, 12, 1)
    same = [rec(i, day=d, ikn=f"2026/1800247-{i}", bedel=10.0 * i) for i in (3, 4, 5)]
    assert all("tekrarlayan_yuklenici" not in codes(a) for a in run(*same))
    # with two other tenders of the pair: 3 distinct tenders -> flag, value 3 (not 5)
    more = same + [rec(6, day=d, ikn="2026/1800300"), rec(7, day=d, ikn="2026/1800301-1")]
    shown = {f["value"] for a in run(*more) for f in a.flags if f["code"] == "tekrarlayan_yuklenici"}
    assert shown == {3}


def test_distinct_base_ikns_still_count_separately():
    d = date(2026, 12, 1)
    recs = [rec(1, day=d, ikn="2026/1800247-1"), rec(2, day=d, ikn="2026/1800248-1"), rec(3, day=d, ikn="2026/1800249")]
    shown = {f["value"] for a in run(*recs) for f in a.flags if f["code"] == "tekrarlayan_yuklenici"}
    assert shown == {3}


# ---------------------------------------------------------------- 2026-12-06: impossible counts, YM conflicts, % floor
def test_impossible_bid_counts_are_doubtful_and_give_no_single_bid_flag():
    from ihale.flags import compute_flags_full
    bad = rec(1, ikn="2026/90", toplam=1, gecerli=2)                       # geçerli > toplam: impossible
    assert not bad.confident("toplam_teklif") and not bad.confident("gecerli_teklif")
    others = [rec(i, ikn=f"2026/9{i}", toplam=1, gecerli=1, idare=f"İDARE {i}") for i in range(2, 8)]
    res, rates = compute_flags_full([StoredRecord(id=i + 1, record=r) for i, r in enumerate([bad] + others)])
    a = res[1]
    assert not codes(a) & {"tek_teklif", "diger_teklifler_elendi"}
    assert "tek_teklif" not in a.computable and "diger_teklifler_elendi" not in a.computable   # out of p
    assert {"toplam_teklif", "gecerli_teklif"} <= {u for u in a.unreadable if isinstance(u, str)}
    assert any(isinstance(u, dict) and u["field"] == "gecerli_teklif" and "kaynağı kontrol" in u["reason"]
               for u in a.unreadable)
    ok = rec(1, toplam=3, gecerli=3)
    assert ok.confident("toplam_teklif") and ok.confident("gecerli_teklif")


def test_same_contract_with_different_yms_makes_the_ikn_ratio_not_computable():
    from ihale import flags as F
    from ihale.flags import compute_flags_full
    # 2025/1302325 shape: the same two contracts republished under other YMs
    recs = [rec(1, day=date(2025, 11, 12), ikn="2025/13", yuklenici="A", bedel=11_950.0, maliyet=33_639.3),
            rec(2, day=date(2025, 11, 12), ikn="2025/13", yuklenici="B", bedel=23_900.0, maliyet=33_639.3),
            rec(3, day=date(2026, 3, 5), ikn="2025/13", yuklenici="A", bedel=11_950.0, maliyet=11_009.3),
            rec(4, day=date(2026, 3, 5), ikn="2025/13", yuklenici="B", bedel=23_900.0, maliyet=22_630.0)]
    stored = [StoredRecord(id=i + 1, record=r) for i, r in enumerate(recs)]
    assert F.ym_conflict_ikns(stored) == {"2025/13"}
    res, _ = compute_flags_full(stored)
    for a in res.values():
        assert a.indicators["bedel_orani"] is None and "bedel_orani" not in codes(a)
        assert "bedel_orani" not in a.computable
        assert any(isinstance(u, dict) and u["field"] == "yaklasik_maliyet" for u in a.unreadable)


def test_different_yms_for_different_contracts_is_not_a_conflict():
    from ihale import flags as F
    lots = [rec(i, ikn="2026/95", yuklenici=f"F{i}", bedel=b, maliyet=m) for i, (b, m) in
            enumerate([(17_500.0, 20_764.5), (16_300.0, 17_816.1)], 1)]
    assert F.ym_conflict_ikns([StoredRecord(id=i + 1, record=r) for i, r in enumerate(lots)]) == set()
    assert all(a.indicators["bedel_orani"] is not None for a in run(*lots))   # rule B per-notice ratio stays


def test_checker_floors_the_shown_percent_like_the_flag():
    # 98.999...% shows as %98 (floor), and the independent checker must agree
    recs = [rec(1, ikn="2026/97", bedel=98.999, maliyet=100.0)]
    for (d, t), rs in {(r.bulletin_date, r.bulletin_type): recs for r in recs}.items():
        Store().replace_day(d, t, rs)
    pipeline.flag_all()
    out = audit_flags.audit(audit_flags.load(config.db_path()))["findings"]
    assert not out.get("bedel_orani_text") and not out.get("bedel_orani_flag")
