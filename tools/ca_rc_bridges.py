#!/usr/bin/env python3
"""Fragilities of California concrete box-girder bridges from the database of Chen et al. (2025), for the dashboard.

Part of ShakeReady. Made by E. Taciroglu.

    python3 tools/ca_rc_bridges.py                         tests itself and writes data/fragility/ca_rc_bridges_2025.json
    python3 tools/ca_rc_bridges.py table <bents> <abutments> hazards/<layer>.json [level id]
                                                           the reference damage table for every bridge of the inventory
                                                           (bents: C1, TCB or MCB; abutments: D or S)
    (from the repository root)

Source: Chen, S., Y. Xie, C. Wu, H. V. Burton, J. E. Padgett and A. Zsarnoczay (2025), Second-generation component
and system-level seismic fragility models for reinforced concrete bridges in California, Earthquake Spectra 41(4),
3234-3253, doi:10.1177/87552930251343634. The database is on DesignSafe as PRJ-5910 (doi:10.17603/ds2-c73m-nj37,
version 1, Open Data Commons Attribution License). The values used here were taken from the copy packaged in the
NHERI SimCenter's Damage and Loss Model Library, version 3.2 (kept unchanged under data/sources/), which records the
row of the database each curve comes from and every correction made to it.

The database sorts bridges into groups by design era, number of spans, bent type and abutment type, and gives each
group several alternative system-level curves from different studies, without weights. Each curve is lognormal in
Sa(1.0 s) for slight, moderate, extensive and complete damage, as Hazus defines those states.

What ShakeReady does with it is a set of choices, CB-01 to CB-08 below. The two that matter most:
  * The National Bridge Inventory does not record bent type or abutment type. They are assumptions the user of the
    dashboard makes, applied to every bridge the set covers and stated in every result. There is no default.
  * Of a group's alternative curves, the one from Mangalathu (2017) for circular columns is used: it is the only
    source with a curve for every multi-span group and every bent type.
"""
import csv
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SOURCE_DIR = os.path.join(ROOT, 'data', 'sources', 'dlml_3.2_california_rc_bridges_2025_systems')
TARGET = os.path.join(ROOT, 'data', 'fragility', 'ca_rc_bridges_2025.json')
STATES = ('None', 'Slight', 'Moderate', 'Extensive', 'Complete')

MATERIALS = ('Continuous Concrete', 'Continuous Prestressed Concrete')                 # CB-01
DESIGNS = ('Box Beam or Girders, Multiple', 'Box Beam or Girders, Single or Spread')
ERAS = (('E1', 1970, 'built in 1970 or earlier'), ('E2', 1990, 'built from 1971 to 1990'), ('E3', None, 'built in 1991 or later'))   # CB-02
SPANS = {'S2': 'two spans', 'S3P': 'three or more spans'}
BENTS = (('C1', 'Single-column bents', 'C1', 'Circ'), ('TCB', 'Two-column bents', 'C2P', 'TCB.Circ'), ('MCB', 'Bents of three to five columns', 'C2P', 'MCB.Circ'))
ABUTMENTS = (('D', 'Diaphragm abutments'), ('S', 'Seat abutments'))
STATUS = 'In use. Chosen when the set was added on 2026-11-29 at the project lead\'s request, and put to him that day; open to review.'
CHOICES = [
    {'id': 'CB-01', 'topic': 'Which bridges the set is applied to',
     'choice': 'Bridges whose main structure is recorded as continuous concrete or continuous prestressed concrete, of box beam or girder design (multiple, or single or spread), with two or more main spans. Every other bridge gets no estimate from this set.',
     'basis': 'The curves used are for continuous, multi-span concrete box-girder bridges (Mangalathu 2017). The inventory codes for simply supported concrete and prestressed concrete describe a different structural system. The paper says the models are for reinforced concrete bridges carried on columns, and that they do not cover skewed or curved decks, pier walls, column-pile shafts, steel decks, or the irregular multi-frame bridges of interchanges. The inventory records skew but none of the others, so the set is applied to bridges it may not suit; this is stated among the limits. The paper does not say whether prestressed box girders belong. They are included because the source classes turn on era, spans, bents, abutments and column shape, and the deck is modeled as elastic; this is ours to judge and is open to review.'},
    {'id': 'CB-02', 'topic': 'Design era',
     'choice': 'From the year built: 1970 or earlier, 1971 to 1990, 1991 or later. The year of reconstruction is not used.',
     'basis': "The paper and the database label the eras 'pre 1970', '1971-1990' and 'post 1991', which leaves 1970 and 1991 unassigned. The paper ties the eras to the design changes that followed the 1971 San Fernando and 1989 Loma Prieta earthquakes, and gives a bridge built in 1980 as an example of the second era. So 1970 goes with the first era and 1991 with the third. A bridge retrofitted since is still treated as of the era it was built in."},
    {'id': 'CB-03', 'topic': 'Number of spans',
     'choice': 'The count of main spans: two, or three or more. Approach spans are not counted.',
     'basis': 'The groups distinguish two spans from three or more. The inventory does not say whether a long bridge is one frame or several; every bridge is treated as a single frame.'},
    {'id': 'CB-04', 'topic': 'Bent type and abutment type',
     'choice': 'The user of the dashboard states them, and what is stated is applied to every bridge the set covers: single-column bents, two-column bents, or bents of three to five columns; diaphragm or seat abutments. Nothing is computed until both are stated.',
     'basis': "The National Bridge Inventory records neither, and the curves differ greatly with both. A default would pass an assumption off as data. The assumption made is written into every table and shown beside every result. For the City of Los Angeles the authors of the database assigned groups from the inventory, from the FHWA's bridge element data (the number of columns) and from Google Street View (the abutment type); such data could replace the assumption where it exists, and has not been brought in."},
    {'id': 'CB-05', 'topic': 'Which of a group\'s alternative curves is used',
     'choice': 'The curve from Mangalathu (2017) for circular columns: 36 curves, one for each era, span count, bent type and abutment type. The other 80 system-level curves of the database are not used.',
     'basis': "The database gives two to nine alternative curves for a group, from different studies, and no weights. Mangalathu (2017) is the only source with a curve for every multi-span group and every bent type, and circular columns the only column shape it covers in all three eras, so results stay comparable across groups. This departs from what the paper suggests: where the details of a bridge are unknown, it proposes drawing at random among a group's curves, and choosing by deck type and column shape where they are known. The rule here was fixed before the paper was read, and the departure was put to the project lead on 2026-11-29."},
    {'id': 'CB-06', 'topic': 'What is left out',
     'choice': 'Single-span bridges, and the component-level models of the database.',
     'basis': 'The single-span curves come from a study of bridges in northeastern Brazil (Cavalcante et al. 2022), which the database takes as its source for single-span bridges; those for diaphragm abutments are the seat-abutment curves with modification factors. A single-span bridge with diaphragm abutments has neither columns nor seats, so in the database it can reach slight and moderate damage only. The paper intends these groups for California; whether to add them was put to the project lead on 2026-11-29. The component-level models describe the same bridges as the system-level ones and must not be applied together with them.'},
    {'id': 'CB-07', 'topic': 'No adjustment of the curves',
     'choice': 'The medians and dispersions are used as given, with no adjustment for skew, span count or the ground at the site. The ground motion is the hazard layer\'s Sa(1.0 s) at the bridge.',
     'basis': 'The database gives no adjustment factors. The source study defines Sa(1.0 s) as the RotD50 value at 5% damping; a hazard layer may define it otherwise, and its own statement applies. Decision DMG-03 covers the site condition.'},
    {'id': 'CB-08', 'topic': 'The copy of the database that was read',
     'choice': 'The system-level curves as packaged in the NHERI SimCenter\'s Damage and Loss Model Library, version 3.2.',
     'basis': 'It records the row of DesignSafe PRJ-5910 (version 1) that each curve comes from and every correction made in packaging. None of the 36 curves used was corrected. DesignSafe itself could not be reached when the set was added. The paper (Earthquake Spectra 41(4), 3234-3253) was read on 2026-11-29 in the copy its authors posted; it prints no curve values to compare with.'},
]


def phi(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def fmt(v):
    """Four decimals, an exact half rounded up, as in the other damage tables (decision DMG-08); blank for no value."""
    return '' if v is None else str(Decimal(v).quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP))


def deg(v):
    return str(Decimal(v).quantize(Decimal('0.00001'), rounding=ROUND_HALF_UP))


def read_source():
    with open(os.path.join(SOURCE_DIR, 'fragility.csv'), encoding='utf-8') as f:
        rows = {r['ID']: r for r in csv.DictReader(f)}
    with open(os.path.join(SOURCE_DIR, 'fragility.json'), encoding='utf-8') as f:
        meta = json.load(f)
    return rows, meta


def fragility_set():
    rows, meta = read_source()
    curves = {}
    for era, _, _ in ERAS:
        for sp in SPANS:
            for bent, _, code, tag in BENTS:
                for ab, _ in ABUTMENTS:
                    cid = f'CRCB.{era}.{sp}.{code}.{ab}.System.BoxGirder.{tag}.M17'
                    r = rows[cid]
                    assert r['Demand-Type'] == 'Spectral Acceleration|1.0' and r['Demand-Unit'] == 'g', cid
                    assert all(r[f'LS{k}-Family'] == 'lognormal' for k in (1, 2, 3, 4)), cid
                    assert 'orrect' not in meta[cid]['Comments'], f'{cid} was corrected in packaging: read the comment and record it'
                    curves[f'{era}.{sp}.{bent}.{ab}'] = {'id': cid, 'medians': [float(r[f'LS{k}-Theta_0']) for k in (1, 2, 3, 4)],
                                                        'betas': [float(r[f'LS{k}-Theta_1']) for k in (1, 2, 3, 4)], 'description': meta[cid]['Description']}
    return {
        'id': 'ca-rc-bridges-2025',
        'name': 'California concrete box-girder bridges (Chen et al. 2025)',
        'source': 'Chen, S., Y. Xie, C. Wu, H. V. Burton, J. E. Padgett and Á. Zsarnóczay (2025). Second-generation component and system-level seismic fragility models for reinforced concrete bridges in California. Earthquake Spectra 41(4), 3234-3253. Database: DesignSafe-CI, PRJ-5910, version 1, doi:10.17603/ds2-c73m-nj37. Curves used: those of Mangalathu (2017), Performance Based Grouping and Fragility Analysis of Box-Girder Bridges in California, PhD thesis, Georgia Institute of Technology',
        'source_url': 'https://doi.org/10.17603/ds2-c73m-nj37',
        'license': 'Open Data Commons Attribution License (the database)',
        'read_from': 'NHERI SimCenter Damage and Loss Model Library, version 3.2: seismic/transportation_network/portfolio/California RC Bridges 2025 (kept under data/sources/dlml_3.2_california_rc_bridges_2025_systems)',
        'implemented_by': 'E. Taciroglu, in tools/ca_rc_bridges.py of ShakeReady',
        'damage_states': list(STATES), 'measure': 'SA1P0',
        'applies': {'materials': list(MATERIALS), 'designs': list(DESIGNS), 'min_spans': 2},
        'eras': [{'id': e, 'to': to, 'label': label} for e, to, label in ERAS],
        'spans': SPANS,
        'assumptions': {'bents': [{'id': b, 'label': label} for b, label, _, _ in BENTS], 'abutments': [{'id': a, 'label': label} for a, label in ABUTMENTS]},
        'curves_in_database': len(rows), 'curves_used': len(curves),
        'transcription': 'The medians and dispersions were read by script from the packaged copy of the database, not typed. The script stops if a curve it uses is missing, is not lognormal in Sa(1.0 s), or was corrected in packaging.',
        'verification': 'A self-test checks that each of the 36 curves has rising medians, that the group of a bridge follows the stated rules, and that the probabilities of the five states sum to 1. The database gives no worked example to reproduce.',
        'decisions': [dict(c, status=STATUS) for c in CHOICES],
        'curves': curves,
    }


def group_of(material, design, spans, year, fset=None):
    """(the bridge's group without bents and abutments, e.g. 'E1.S3P', None) or (None, why the set has no curve for it)."""
    if material not in MATERIALS or design not in DESIGNS:
        return None, 'not a continuous concrete box girder'
    if spans < 2:
        return None, 'a single span'
    if not year or year < 1800:
        return None, 'no year built on record'
    era = next(e for e, to, _ in ERAS if to is None or year <= to)
    return f"{era}.{'S2' if spans == 2 else 'S3P'}", None


def damage(sa1, curve):
    """Probabilities of the five states, the four ordered chances of reaching each state or worse, the labels."""
    if sa1 <= 0:
        ex = [0.0, 0.0, 0.0, 0.0]
    else:
        ex = [phi(math.log(sa1 / m) / b) for m, b in zip(curve['medians'], curve['betas'])]
        for i in range(1, 4):
            ex[i] = min(ex[i], ex[i - 1])                    # a worse state is never the more likely to be reached (DMG-04)
    p = [1.0 - ex[0], ex[0] - ex[1], ex[1] - ex[2], ex[2] - ex[3], ex[3]]
    best = 0
    for i in range(1, 5):
        if p[i] > p[best]:
            best = i
    acc, s50 = 0.0, 0
    for i in range(4, 0, -1):
        acc += p[i]
        if acc >= 0.5:
            s50 = i
            break
    return p, ex, STATES[best], STATES[s50]


COLUMNS = ['structure_number', 'latitude', 'longitude', 'county', 'year_built', 'main_material', 'main_design', 'main_spans', 'group', 'curve', 'sa10_g',
           'median_slight_g', 'median_moderate_g', 'median_extensive_g', 'median_complete_g', 'beta_slight', 'beta_moderate', 'beta_extensive', 'beta_complete',
           'p_none', 'p_slight', 'p_moderate', 'p_extensive', 'p_complete', 'p_slight_or_worse', 'p_moderate_or_worse', 'p_extensive_or_worse',
           'most_likely_state', 'state_with_50pct_chance_or_worse', 'note']


def table(bents, abutments, hazard_path, level_id=None):
    sys.path.insert(0, os.path.join(HERE, 'vendor'))
    from sr_hazardmaker import grid as hazard_grid
    assert bents in [b for b, *_ in BENTS] and abutments in [a for a, _ in ABUTMENTS]
    with open(TARGET, encoding='utf-8') as f:
        fset = json.load(f)
    with open(os.path.join(ROOT, 'data', 'bridges.json'), encoding='utf-8') as f:
        b = json.load(f)
    F = {name: i for i, name in enumerate(b['fields'])}
    h = hazard_grid.load(hazard_path)
    hazard_grid.validate(h)
    level = next((lv for lv in h['levels'] if lv['id'] == (level_id or h.get('default_level'))), h['levels'][0])
    rows = []
    for r in b['rows']:
        material, design = b['kinds'][r[F['kind_i']]], b['types'][r[F['type_i']]]
        head = [str(r[F['structure_num']]), deg(r[F['lat']]), deg(r[F['lng']]), b['counties'][r[F['county_i']]], str(r[F['year_built']]), material, design, str(r[F['spans_main']])]
        sa1 = hazard_grid.value_at(h, level['measures']['SA1P0'], r[F['lat']], r[F['lng']])
        g, why = group_of(material, design, r[F['spans_main']], r[F['year_built']])
        if g is None:
            rows.append(head + ['', '', fmt(sa1)] + [''] * 18 + ['no curve in this set: ' + why])
            continue
        key = f"{g.split('.')[0]}.{g.split('.')[1]}.{bents}.{abutments}"
        c = fset['curves'][key]
        mid = [key, c['id'], fmt(sa1)] + [fmt(v) for v in c['medians']] + [fmt(v) for v in c['betas']]
        if sa1 is None:
            rows.append(head + mid + [''] * 10 + ['outside the hazard layer'])
            continue
        p, ex, likely, s50 = damage(sa1, c)
        rows.append(head + mid + [fmt(v) for v in p] + [fmt(ex[0]), fmt(ex[1]), fmt(ex[2]), likely, s50, ''])
    return COLUMNS, rows


def self_test():
    fset = fragility_set()
    assert len(fset['curves']) == 36 and fset['curves_in_database'] == 116
    for key, c in fset['curves'].items():
        assert all(a < b for a, b in zip(c['medians'], c['medians'][1:])), key
        assert all(0.2 < x < 2.0 for x in c['betas']), key
        era, sp, bent, ab = key.split('.')
        assert f'.{era}.{sp}.' in c['id'] and c['id'].endswith('.M17') and f'.{ab}.System.' in c['id']
        for sa in (0.0, 0.05, 0.3, 1.0, 5.0):
            p, ex, likely, s50 = damage(sa, c)
            assert abs(sum(p) - 1) < 1e-12 and all(-1e-12 <= x <= 1 + 1e-12 for x in p) and all(a >= b for a, b in zip(ex, ex[1:]))
        assert damage(0.0, c)[0] == [1.0, 0.0, 0.0, 0.0, 0.0] and damage(50.0, c)[0][4] > 0.95
    G = lambda *a: group_of(*a)
    assert G('Continuous Concrete', 'Box Beam or Girders, Multiple', 2, 1970) == ('E1.S2', None)
    assert G('Continuous Concrete', 'Box Beam or Girders, Multiple', 3, 1971) == ('E2.S3P', None)
    assert G('Continuous Prestressed Concrete', 'Box Beam or Girders, Single or Spread', 7, 1990) == ('E2.S3P', None)
    assert G('Continuous Prestressed Concrete', 'Box Beam or Girders, Multiple', 2, 1991) == ('E3.S2', None)
    assert G('Continuous Concrete', 'Box Beam or Girders, Multiple', 1, 1980)[0] is None and G('Prestressed Concrete', 'Box Beam or Girders, Multiple', 3, 1980)[0] is None
    assert G('Continuous Concrete', 'Slab', 3, 1980)[0] is None and G('Steel', 'Box Beam or Girders, Multiple', 3, 1980)[0] is None
    assert G('Continuous Concrete', 'Box Beam or Girders, Multiple', 3, 0)[0] is None
    return fset


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'table':
        if len(sys.argv) < 5:
            sys.exit(__doc__)
        columns, rows = table(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] if len(sys.argv) > 5 else None)
        w = csv.writer(sys.stdout, lineterminator='\n')
        w.writerow(columns)
        w.writerows(rows)
    else:
        fset = self_test()
        with open(TARGET, 'w', encoding='utf-8') as f:
            json.dump(fset, f, indent=1, ensure_ascii=False)
        print(f"self-test passed; wrote {os.path.relpath(TARGET, ROOT)}: {fset['curves_used']} curves of {fset['curves_in_database']} in the database")
        with open(os.path.join(ROOT, 'data', 'bridges.json'), encoding='utf-8') as f:
            b = json.load(f)
        F = {name: i for i, name in enumerate(b['fields'])}
        import collections
        c = collections.Counter()
        for r in b['rows']:
            g, why = group_of(b['kinds'][r[F['kind_i']]], b['types'][r[F['type_i']]], r[F['spans_main']], r[F['year_built']])
            c[g or 'none: ' + why] += 1
        covered = sum(n for k, n in c.items() if not k.startswith('none'))
        print(f"bridges of the inventory the set covers: {covered:,} of {len(b['rows']):,}")
        for k in sorted(c):
            print(f'   {k:45} {c[k]:6,}')
