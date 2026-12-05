#!/usr/bin/env python3
"""Build the inventory of California hospital buildings from two files published by HCAI.

Part of ShakeReady. Made by E. Taciroglu.

HCAI is California's Department of Health Care Access and Information (formerly OSHPD). It rates every general acute
care hospital building for earthquake performance and republishes its list every two weeks. Neither file is kept in
this repository: both are HCAI's, and are recorded by checksum.

Inputs, downloaded together so that they describe the same day:
    Hospital Building Data (CSV), from https://data.chhs.ca.gov/dataset/hospital-building-data
        one row for each seismically separate structure of a hospital: status, Structural Performance Category
        (SPC), stories, height, building code, year completed, and the hospital's coordinates
    The Google Earth file of General Acute Care Facilities (.kmz, or the .kml inside it), linked from
    https://hcai.ca.gov/facilities/building-safety/facility-detail/
        one placemark for each hospital, with its address, its site plan and a table of its buildings that adds the
        Nonstructural Performance Category (NPC), the two HAZUS scores, the date by which acute care is to leave
        the building, and whether the building is instrumented
Outputs:
    data/hcai_hospital_buildings.geojson     the inventory the dashboard reads, one point for each building
    data/hcai_hospital_buildings.csv         the same buildings and attributes as a table

What the script does, and nothing else (decisions HSP-01 to HSP-06 on the Methods page):

  * Keeps the rows whose status is "OSHPD 1-In Service": buildings of general acute care hospitals in service.
    Rows with any other status are left out and counted: proposed and under construction, parts that are not
    independent buildings, equipment yards, tanks, tunnels, other structures that are not buildings, and buildings
    that hold no general acute care (HSP-01).
  * Leaves out a row whose city is the placeholder "Facility City" where it repeats, in every other column, a row
    that names the city (HSP-02). Afterwards no building number appears twice, and the script stops if one does.
  * Places every building at its hospital's coordinates. HCAI publishes one position for a hospital and none for
    a building, so the buildings of one hospital share a point (HSP-03).
  * Reads both files as Windows-1252 text, which is what they are: a few names carry a dash or an apostrophe that
    is not valid UTF-8, though the Google Earth file declares UTF-8 (HSP-04).
  * Joins the Google Earth file's table on the building number, after checking that the two files agree for every
    building kept, on hospital, status, SPC rating, stories, height, code year, year completed and position. It
    stops if they do not: the two files would then be of different days. Where they hold the same thing, the value
    of the Hospital Building Data is used (HSP-05).
  * Adds two values read from the SPC rating, kept beside it: the category without the mark "s", and whether HCAI
    has confirmed the rating, which is what the mark records (HSP-06).

No recorded value is corrected. Oddities are printed when the script runs, and left as they are.

Run from the repository root:

    python3 tools/build_hospital_buildings.py <Hospital Building Data .csv> <Google Earth .kmz or .kml> [--retrieved YYYY-MM-DD]
"""
import collections
import csv
import datetime
import hashlib
import html
import io
import json
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "hcai_hospital_buildings.geojson")
OUT_CSV = os.path.join(ROOT, "data", "hcai_hospital_buildings.csv")

TITLE = "California hospital buildings by HCAI"
PUBLISHER = "Department of Health Care Access and Information (HCAI), State of California"
CSV_PAGE = "https://data.chhs.ca.gov/dataset/hospital-building-data"
KML_PAGE = "https://hcai.ca.gov/facilities/building-safety/facility-detail/"

CSV_COLUMNS = ["County Code", "Perm ID", "Facility Name", "City", "Building Nbr", "Building Name", "Building Status", "SPC Rating *",
               "Building URL", "Height (ft)", "Stories", "Building Code", "Building Code Year", "Year Completed", "AB 1882 Notice",
               "Latitude", "Longitude", "Count"]
KML_COLUMNS = ("BLD #", "BLD Name", "Status", "SPC", "Remove GAC Services Date", "2007 HAZUS Score", "2010 HAZUS Score", "NPC", "Stories",
               "Height (ft)", "Code Year", "Year Built", "Instrumented")
KML_CAPTION = re.compile(r"^Acute Care Buildings at facility as of (\d{1,2})/(\d{1,2})/(\d{4}):$")
IN_SERVICE = "OSHPD 1-In Service"
PLACEHOLDER_CITY = "Facility City"
SPC_CATEGORIES = ("1", "2", "3", "4", "4D", "5")
NOT_RATED = ("N/A", "NA", "NYA")                    # not applicable, and not yet available, as HCAI writes them
UNKNOWN = ("", "unknown")

ATTRIBUTES = collections.OrderedDict([
    ("building_number", "HCAI's number for the building: 'Building Nbr' of the Hospital Building Data, 'assigned to seismically separate building in a hospital campus'."),
    ("building_name", "'Building Name', the name the hospital gave HCAI, as recorded."),
    ("facility_number", "'Perm ID', HCAI's number for the hospital."),
    ("facility_name", "'Facility Name', the name of the general acute care hospital, as recorded."),
    ("facility_address", "The hospital's street address, as written in HCAI's Google Earth file. Blank where that file gives none."),
    ("city", "'City', as recorded."),
    ("county_number", "The county's number, the first part of 'County Code'."),
    ("county", "The county's name, the second part of 'County Code'."),
    ("building_status", "'Building Status', as recorded. Every building of this inventory reads 'OSHPD 1-In Service'."),
    ("spc_rating", "'SPC Rating *', HCAI's Structural Performance Category, as recorded: 1 to 5, with 's' added where HCAI has not confirmed the rating, and N/A where none applies. HCAI: SPC 1 is assigned to buildings that may be at risk of collapse in a strong earthquake, SPC 5 to buildings reasonably capable of providing services to the public following strong ground motion."),
    ("spc", "The category of 'spc_rating' without the mark 's': 1, 2, 3, 4, 4D or 5. Blank where the building has no rating."),
    ("spc_confirmed", "'Yes' where 'spc_rating' carries no 's', 'No' where it does: HCAI adds the 's' where it has not yet confirmed the rating. Blank where the building has no rating."),
    ("npc_rating", "HCAI's Nonstructural Performance Category, as written under 'NPC' in its Google Earth file. Blank where that file reads NA."),
    ("hazus_score_2007", "'2007 HAZUS Score' of HCAI's Google Earth file, a percentage. HCAI describes the score as a building's probability of collapse in a significant earthquake, assessed with HAZUS. Blank where none is given."),
    ("hazus_score_2010", "'2010 HAZUS Score' of HCAI's Google Earth file, a percentage, as for the 2007 score. Blank where none is given."),
    ("remove_gac_services_date", "'Remove GAC Services Date' of HCAI's Google Earth file, as written (month/day/year): the date by which general acute care services are to leave the building. Blank where none is given."),
    ("ab1882_notice", "'AB 1882 Notice', HCAI's public notice for the building, as recorded. Blank where there is none."),
    ("instrumented", "'Instrumented' of HCAI's Google Earth file, as written: Yes, Yes Non-CSMIP, or No."),
    ("stories", "'Stories', as recorded. Blank where HCAI gives none. A few read 0: passages, vaults and the like."),
    ("height_ft", "'Height (ft)', in feet, as recorded. Blank where HCAI gives none."),
    ("building_code", "'Building Code', the code the building was designed to, as recorded. 'Unknown' is HCAI's word."),
    ("building_code_year", "'Building Code Year', the year of that code. Blank where the code is unknown."),
    ("year_completed", "'Year Completed', as recorded. Blank where HCAI gives none."),
    ("building_url", "'Building URL': the building's page in HCAI's eServices portal, which lists the projects in the building."),
    ("site_plan_url", "The hospital's site plan at HCAI ('Open key plans' in its Google Earth file), which shows where each building stands. Blank where that file links none."),
])

ABOUT = ("The %s buildings of California's general acute care hospitals that the Department of Health Care Access and Information (HCAI) lists "
         "as in service, at %s hospitals, as HCAI's files stood on %s. Each has HCAI's seismic ratings (SPC and NPC), its HAZUS scores where "
         "HCAI gives them, stories, height, building code and year completed. HCAI's files give no structural system. Every building is placed "
         "at its hospital's coordinates, the only position HCAI publishes, so the buildings of one hospital share a point: use the site plan "
         "linked from each building to tell them apart. Values are as HCAI recorded them; attributes are explained under 'attributes'. Built by "
         "tools/build_hospital_buildings.py; sources, choices and checksums are at methods.html. Part of ShakeReady.")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def decode(raw):
    """The text of a file, and the encoding it was read as. HSP-04: both files are Windows-1252 text, though the Google
    Earth file declares UTF-8. UTF-8 is tried first, so that a later file that is valid UTF-8 is read as such."""
    try:
        return raw.decode("utf-8"), "UTF-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252"), "Windows-1252"          # stops on a byte Windows-1252 does not define


def beyond_ascii(text):
    c = collections.Counter(ch for ch in text if ord(ch) > 127)
    return ", ".join(f"{ch!r} {n}" for ch, n in sorted(c.items())) or "none"


def number(text):
    """A recorded number, whole where it is written whole. None where blank."""
    t = text.strip()
    if t == "":
        return None
    return float(t) if "." in t else int(t)


def read_buildings(path):
    """The rows of the Hospital Building Data file, as dictionaries of text, and facts about the file."""
    raw = open(path, "rb").read()
    text, encoding = decode(raw)                                    # HSP-04
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    got = list(rows[0].keys()) if rows else []
    if got != CSV_COLUMNS:
        raise SystemExit(f"The columns of {os.path.basename(path)} are not the ones this script was written for.\n  expected {CSV_COLUMNS}\n  found    {got}\n"
                         "Read the new layout before changing the script.")
    return rows, {"file": os.path.basename(path), "sha256": sha256(raw), "bytes": len(raw), "rows": len(rows),
                  "encoding": encoding, "beyond_ascii": beyond_ascii(text)}


def cell(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ").strip()


def read_google_earth(path):
    """HCAI's Google Earth file: each hospital's position, address and site plan, and its table of buildings."""
    raw = open(path, "rb").read()
    fact = {"file": os.path.basename(path), "sha256": sha256(raw), "bytes": len(raw)}
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".kml")]
            if len(names) != 1:
                raise SystemExit(f"{os.path.basename(path)} should hold one .kml file; it holds {names}.")
            kml = z.read(names[0])
        fact.update(kml=names[0], kml_sha256=sha256(kml), kml_bytes=len(kml))
    else:
        kml = raw
    text, encoding = decode(kml)                                    # HSP-04
    fact.update(encoding=encoding, beyond_ascii=beyond_ascii(text))
    hospitals, buildings, dates = {}, {}, set()
    for pm in re.findall(r"<Placemark>(.*?)</Placemark>", text, re.S):
        point = re.search(r"<Point>\s*<coordinates>\s*([-\d.]+),([-\d.]+)", pm)
        desc = re.search(r"<description>\s*<!\[CDATA\[(.*?)\]\]>\s*</description>", pm, re.S)
        if not point or not desc:
            continue                                                 # county outlines and the like
        desc = desc.group(1)
        tables = [(cell(cap), tab) for cap, tab in re.findall(r"<p><u>(.*?)</u></p>\s*<table[^>]*>(.*?)</table>", desc, re.S)]
        acute = [(KML_CAPTION.match(cap), tab) for cap, tab in tables if KML_CAPTION.match(cap)]
        if not acute:
            continue                                                 # a hospital with no general acute care buildings: psychiatric
        name = html.unescape(re.search(r"<name>(.*?)</name>", pm, re.S).group(1)).strip()
        number_ = re.search(r"-\s*(\d{5})\s*$", name)
        if not number_ or len(acute) != 1:
            raise SystemExit(f"Could not read the placemark {name!r} of the Google Earth file: no facility number at the end of its name, or more than one table of acute care buildings.")
        fid = number_.group(1)
        if fid in hospitals:
            raise SystemExit(f"Facility {fid} has two placemarks with acute care buildings in the Google Earth file.")
        m, table = acute[0]
        dates.add(datetime.date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat())
        address = re.search(r'<font color="red"><b>(.*?)</b></font>', desc, re.S)
        plan = re.search(r'href="(https://hcai\.ca\.gov/document/site-plan-[^"]+)"', desc)
        hospitals[fid] = {"lon": float(point.group(1)), "lat": float(point.group(2)),
                          "address": (cell(address.group(1)) or None) if address else None, "plan": plan.group(1) if plan else None}
        trs = re.findall(r"<tr>(.*?)</tr>", table, re.S)
        head = tuple(cell(c) for c in re.findall(r"<th[^>]*>(.*?)</th>", trs[0], re.S))
        if head != KML_COLUMNS:
            raise SystemExit(f"The building table of facility {fid} in the Google Earth file has columns this script was not written for:\n  {head}")
        for tr in trs[1:]:
            cells = [cell(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(cells) != len(head):
                raise SystemExit(f"A row of facility {fid}'s building table has {len(cells)} cells, not {len(head)}.")
            row = dict(zip(head, cells), facility=fid)
            if row["BLD #"] in buildings and buildings[row["BLD #"]] != row:
                raise SystemExit(f"{row['BLD #']} is listed twice in the Google Earth file, differently.")
            buildings[row["BLD #"]] = row
    if len(dates) != 1:
        raise SystemExit(f"The Google Earth file's tables should carry one date; they carry {sorted(dates)}.")
    fact.update(as_of=dates.pop(), hospitals=len(hospitals), buildings=len(buildings))
    return hospitals, buildings, fact


def same_number(a, b):
    """A value of the building file against the Google Earth file's, which writes Unknown where the other is blank."""
    a, b = a.strip(), b.strip()
    if a == "":
        return b.lower() in UNKNOWN
    try:
        return float(a) == float(b)
    except ValueError:
        return False


def build(rows, hospitals, ge):
    by_status = collections.Counter(r["Building Status"] for r in rows)
    kept, repeated, seen = [], [], {}
    others = collections.Counter(tuple(v for k, v in r.items() if k != "City") for r in rows)
    for r in rows:
        if r["Building Status"] != IN_SERVICE:                      # HSP-01
            continue
        if r["City"] == PLACEHOLDER_CITY:                           # HSP-02
            if others[tuple(v for k, v in r.items() if k != "City")] < 2:
                raise SystemExit(f"{r['Building Nbr']} has the placeholder city and no other row repeats it. Read the row before going on.")
            repeated.append(r["Building Nbr"])
            continue
        kept.append(r)
    for r in kept:
        if r["Building Nbr"] in seen:
            raise SystemExit(f"{r['Building Nbr']} appears twice among the buildings in service.")
        seen[r["Building Nbr"]] = r

    differ = []
    for r in kept:                                                  # HSP-05: the two files must describe the same day
        g = ge.get(r["Building Nbr"])
        if g is None:
            differ.append((r["Building Nbr"], "not in the Google Earth file")); continue
        h = hospitals[g["facility"]]
        spc = lambda v: "N/A" if v in NOT_RATED else v
        tests = (("hospital", g["facility"] == r["Perm ID"]), ("status", g["Status"] == r["Building Status"]), ("SPC", spc(g["SPC"]) == spc(r["SPC Rating *"])),
                 ("stories", same_number(r["Stories"], g["Stories"])), ("height", same_number(r["Height (ft)"], g["Height (ft)"])),
                 ("code year", same_number(r["Building Code Year"], g["Code Year"])), ("year completed", same_number(r["Year Completed"], g["Year Built"])),
                 ("position", abs(h["lat"] - float(r["Latitude"])) < 1e-6 and abs(h["lon"] - float(r["Longitude"])) < 1e-6))
        differ += [(r["Building Nbr"], what) for what, ok in tests if not ok]
    if differ:
        raise SystemExit(f"The two files disagree on {len(differ)} points, such as {differ[:8]}. They are probably not of the same day: download both again, together.")

    feats = []
    for r in kept:
        g, h = ge[r["Building Nbr"]], hospitals[r["Perm ID"]]
        code, county = r["County Code"].split(" - ", 1)
        rating = r["SPC Rating *"].strip()
        if rating in NOT_RATED:
            category = confirmed = None
        else:
            category, confirmed = (rating[:-1], "No") if rating.endswith("s") else (rating, "Yes")       # HSP-06
            if category not in SPC_CATEGORIES:
                raise SystemExit(f"{r['Building Nbr']} has the SPC rating {rating!r}, which this script does not know.")
        if g["Instrumented"] not in ("Yes", "Yes Non-CSMIP", "No"):
            raise SystemExit(f"{r['Building Nbr']}: 'Instrumented' reads {g['Instrumented']!r}, which this script does not know.")
        p = collections.OrderedDict([
            ("building_number", r["Building Nbr"]), ("building_name", r["Building Name"]),
            ("facility_number", r["Perm ID"]), ("facility_name", r["Facility Name"]), ("facility_address", h["address"]),
            ("city", r["City"]), ("county_number", code), ("county", county),
            ("building_status", r["Building Status"]),
            ("spc_rating", rating), ("spc", category), ("spc_confirmed", confirmed),
            ("npc_rating", None if g["NPC"] in NOT_RATED or g["NPC"] == "" else g["NPC"]),
            ("hazus_score_2007", number(g["2007 HAZUS Score"])), ("hazus_score_2010", number(g["2010 HAZUS Score"])),
            ("remove_gac_services_date", g["Remove GAC Services Date"] or None),
            ("ab1882_notice", r["AB 1882 Notice"] or None), ("instrumented", g["Instrumented"]),
            ("stories", number(r["Stories"])), ("height_ft", number(r["Height (ft)"])),
            ("building_code", r["Building Code"]), ("building_code_year", number(r["Building Code Year"])), ("year_completed", number(r["Year Completed"])),
            ("building_url", r["Building URL"]), ("site_plan_url", h["plan"]),
        ])
        assert list(p) == list(ATTRIBUTES), "every attribute written is described, in the same order"
        feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [float(r["Longitude"]), float(r["Latitude"])]}, "properties": p})   # HSP-03
    return feats, kept, {"by_status": by_status, "repeated": repeated}


def check(rows_path, feats, facts):
    """Read the building file a second time, by position rather than by name, and compare every building written with its row."""
    table = list(csv.reader(io.StringIO(decode(open(rows_path, "rb").read())[0], newline="")))
    col = {name: i for i, name in enumerate(table[0])}
    source = collections.defaultdict(list)
    for line in table[1:]:
        source[line[col["Building Nbr"]]].append(line)
    in_service = [l for l in table[1:] if l[col["Building Status"]] == IN_SERVICE]
    assert len(feats) == len(in_service) - len(facts["repeated"]) == len({f["properties"]["building_number"] for f in feats})
    text = lambda v: "" if v is None else str(v)
    for f in feats:
        p, (lon, lat) = f["properties"], f["geometry"]["coordinates"]
        lines = [l for l in source[p["building_number"]] if l[col["City"]] != PLACEHOLDER_CITY]
        assert len(lines) == 1, p["building_number"]
        l = lines[0]
        assert l[col["Building Status"]] == IN_SERVICE == p["building_status"]
        for attr, name in (("building_name", "Building Name"), ("facility_number", "Perm ID"), ("facility_name", "Facility Name"), ("city", "City"),
                           ("spc_rating", "SPC Rating *"), ("building_code", "Building Code"), ("building_url", "Building URL"), ("ab1882_notice", "AB 1882 Notice")):
            assert text(p[attr]) == l[col[name]], (p["building_number"], attr)
        for attr, name in (("stories", "Stories"), ("height_ft", "Height (ft)"), ("building_code_year", "Building Code Year"), ("year_completed", "Year Completed")):
            assert (p[attr] is None and l[col[name]] == "") or float(l[col[name]]) == p[attr], (p["building_number"], attr)
        assert f"{p['county_number']} - {p['county']}" == l[col["County Code"]]
        assert float(l[col["Latitude"]]) == lat and float(l[col["Longitude"]]) == lon
        assert 32.3 < lat < 42.1 and -124.6 < lon < -114.0, (p["building_number"], "outside California")
        assert (p["spc"] is None) == (p["spc_confirmed"] is None) == (p["spc_rating"] in NOT_RATED)
        if p["spc"] is not None:
            assert p["spc"] + ("" if p["spc_confirmed"] == "Yes" else "s") == p["spc_rating"]
        for attr in ("hazus_score_2007", "hazus_score_2010"):
            assert p[attr] is None or 0 <= p[attr] <= 100, (p["building_number"], attr)


def write(feats, about, provenance):
    out = collections.OrderedDict([("type", "FeatureCollection"), ("name", TITLE), ("about", about),
                                   ("made_by", "E. Taciroglu (tools/build_hospital_buildings.py, ShakeReady)"),
                                   ("provenance", provenance), ("attributes", ATTRIBUTES)])
    head = json.dumps(out, ensure_ascii=False, indent=1)[:-2]                      # one building per line, so changes can be read
    body = ",\n".join(json.dumps(f, ensure_ascii=False) for f in feats)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(head + ',\n "features": [\n' + body + "\n ]\n}\n")
    json.load(open(OUT, encoding="utf-8"))                                           # the file reads back as JSON
    names = list(ATTRIBUTES)
    with open(OUT_CSV, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names[:8] + ["latitude", "longitude"] + names[8:])
        for ft in feats:
            p, (lon, lat) = ft["properties"], ft["geometry"]["coordinates"]
            v = ["" if p[k] is None else p[k] for k in names]
            w.writerow(v[:8] + [lat, lon] + v[8:])


def main(argv):
    args, retrieved = list(argv), datetime.date.today().isoformat()
    if "--retrieved" in args:                                       # the day the files were downloaded, where it is not today
        i = args.index("--retrieved")
        retrieved = datetime.date.fromisoformat(args[i + 1]).isoformat()
        del args[i:i + 2]
    if len(args) != 2:
        sys.exit(__doc__)
    csv_path, ge_path = args
    rows, csv_fact = read_buildings(csv_path)
    hospitals, ge, ge_fact = read_google_earth(ge_path)
    feats, kept, facts = build(rows, hospitals, ge)
    check(csv_path, feats, facts)

    P = [f["properties"] for f in feats]
    points = collections.Counter(tuple(f["geometry"]["coordinates"]) for f in feats)
    n_hosp = len({p["facility_number"] for p in P})
    left_out = collections.OrderedDict(sorted(((k, v) for k, v in facts["by_status"].items() if k != IN_SERVICE), key=lambda kv: (-kv[1], kv[0])))
    provenance = collections.OrderedDict([
        ("source", PUBLISHER), ("as_of", ge_fact["as_of"]), ("retrieved", retrieved),
        ("source_files", [
            collections.OrderedDict([("title", "Hospital Building Data (CSV)"), ("page", CSV_PAGE), ("file", csv_fact["file"]), ("sha256", csv_fact["sha256"]),
                                     ("bytes", csv_fact["bytes"]), ("rows", csv_fact["rows"])]),
            collections.OrderedDict([("title", "Google Earth file of General Acute Care Facilities"), ("page", KML_PAGE)] + [(k, ge_fact[k]) for k in ("file", "sha256", "bytes", "kml", "kml_sha256", "kml_bytes") if k in ge_fact]),
        ]),
        ("rows_in_source", csv_fact["rows"]), ("rows_in_service", facts["by_status"][IN_SERVICE]), ("rows_left_out_as_repeated", len(facts["repeated"])),
        ("buildings", len(feats)), ("hospitals", n_hosp), ("points", len(points)),
        ("rows_left_out_by_status", left_out),
        ("script", "tools/build_hospital_buildings.py"), ("decisions", "HSP-01 to HSP-06, at methods.html"),
    ])
    as_of = datetime.date.fromisoformat(ge_fact["as_of"])
    write(feats, ABOUT % (f"{len(feats):,}", f"{n_hosp:,}", f"{as_of.day} {as_of.strftime('%B %Y')}"), provenance)

    count = lambda cond: sum(1 for p in P if cond(p))
    tally = lambda key: ", ".join(f"{k} {v}" for k, v in sorted(collections.Counter(str(p[key]) for p in P).items()))
    print(f"read {csv_fact['file']}: {csv_fact['rows']} rows, {csv_fact['bytes']} bytes, sha256 {csv_fact['sha256']}; read as {csv_fact['encoding']}, characters beyond ASCII: {csv_fact['beyond_ascii']}")
    print(f"read {ge_fact['file']}: {ge_fact['hospitals']} hospitals with acute care buildings, {ge_fact['buildings']} buildings listed, as of {ge_fact['as_of']}; {ge_fact['bytes']} bytes, sha256 {ge_fact['sha256']}"
          + (f"; inside it {ge_fact['kml']}, {ge_fact['kml_bytes']} bytes, sha256 {ge_fact['kml_sha256']}" if "kml" in ge_fact else "") + f"; read as {ge_fact['encoding']}, characters beyond ASCII: {ge_fact['beyond_ascii']}")
    print(f"wrote {os.path.relpath(OUT, ROOT)} and {os.path.relpath(OUT_CSV, ROOT)}: {len(feats)} buildings of {n_hosp} hospitals at {len(points)} points, in {len({p['county'] for p in P})} counties")
    print(f"   rows in service {facts['by_status'][IN_SERVICE]}; left out as repeated with the placeholder city: {facts['repeated']}")
    print(f"   rows left out by status ({sum(left_out.values())}):")
    for k, v in left_out.items():
        print(f"      {v:5d}  {k}")
    print(f"   the two files agree on every building kept: hospital, status, SPC, stories, height, code year, year completed, position")
    print(f"   buildings at one point: at most {max(points.values())}; points with a single building: {sum(1 for v in points.values() if v == 1)}; points shared by two hospitals: "
          f"{sum(1 for pt in points if len({p['facility_number'] for f, p in zip(feats, P) if tuple(f['geometry']['coordinates']) == pt}) > 1)}")
    print(f"   SPC category: {tally('spc')}")
    print(f"   SPC confirmed: {tally('spc_confirmed')}")
    print(f"   NPC as recorded: {tally('npc_rating')}")
    print(f"   instrumented: {tally('instrumented')}")
    print(f"   HAZUS scores: 2007 on {count(lambda p: p['hazus_score_2007'] is not None)}, 2010 on {count(lambda p: p['hazus_score_2010'] is not None)}, either on {count(lambda p: p['hazus_score_2007'] is not None or p['hazus_score_2010'] is not None)}, both on {count(lambda p: p['hazus_score_2007'] is not None and p['hazus_score_2010'] is not None)}")
    print(f"   blank: stories {count(lambda p: p['stories'] is None)}, height {count(lambda p: p['height_ft'] is None)}, code year {count(lambda p: p['building_code_year'] is None)}, year completed {count(lambda p: p['year_completed'] is None)}, "
          f"address {count(lambda p: p['facility_address'] is None)}, site plan {count(lambda p: p['site_plan_url'] is None)}, remove-services date {count(lambda p: p['remove_gac_services_date'] is None)}, notice {count(lambda p: p['ab1882_notice'] is None)}")
    print("left as recorded:")
    print(f"   stories 0 ({count(lambda p: p['stories'] == 0)}): " + "; ".join(f"{p['facility_name']}, {p['building_name']}" for p in P if p["stories"] == 0))
    print(f"   height 0 ({count(lambda p: p['height_ft'] == 0)}): " + "; ".join(f"{p['facility_name']}, {p['building_name']}" for p in P if p["height_ft"] == 0))
    print("   completed before the year of its code: " + "; ".join(f"{p['facility_name']}, {p['building_name']} ({p['year_completed']}, code {p['building_code_year']})" for p in P
                                                                    if p["year_completed"] is not None and p["building_code_year"] is not None and p["year_completed"] < p["building_code_year"]))
    cities = collections.defaultdict(set)
    for p in P:
        cities[p["facility_number"]].add(p["city"])
    print("   hospitals whose buildings name more than one city: " + "; ".join(f"{k} {sorted(v)}" for k, v in sorted(cities.items()) if len(v) > 1))
    print(f"   in service with no SPC rating: " + "; ".join(f"{p['facility_name']}, {p['building_name']} ({p['building_number']})" for p in P if p["spc"] is None))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
