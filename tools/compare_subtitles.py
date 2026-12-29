"""Offline timing and wording review for a reference and a generated subtitle file.

Run from the repository root with python -m tools.compare_subtitles --help.
The report includes the supplied text. Keep it local when comparing private files.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.titles import title_key

NEAR_MS = 300
MUSIC = re.compile(r"♪|♫|♬")
OTHER_STYLE = re.compile(r"^(?:songs?|lyrics?|karaoke|signs?|title|credits?|op|ed)(?:[\d _-]|$)", re.I)
REPEATS = re.compile(r"(.{1,6}?)\1{4,}")


@dataclass(frozen=True)
class Cue:
    id: int
    start: int
    end: int
    text: str
    style: str = ""
    other: bool = False


def millis(stamp: str) -> int:
    h, m, s, frac = re.split(r"[:,.]", stamp.strip())
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(frac[:3].ljust(3, "0"))


def read_cues(path: Path, other_styles=()) -> list[Cue]:
    """Read UTF-8 ASS/SSA dialogue or SRT. IDs are one-based file ordinals."""
    data = path.read_text(encoding="utf-8-sig")
    other_styles = {s.casefold() for s in other_styles}
    cues = []

    def add(start, end, text, style=""):
        start, end = millis(start), millis(end)
        if end <= start:
            raise ValueError(f"{path.name} has an invalid interval at {start} ms")
        text = re.sub(r"\{\\[^}]*\}|</?(?:[bius]|font)(?:\s[^>]*)?>", "", text, flags=re.I)
        text = re.sub(r"\\[Nn]", "\n", text).replace(r"\h", " ").strip()
        other = bool(style.casefold() in other_styles or OTHER_STYLE.search(style) or MUSIC.search(text))
        cues.append(Cue(len(cues) + 1, start, end, text, style, other))

    if path.suffix.lower() in {".ass", ".ssa"}:
        fields = "layer start end style name marginl marginr marginv effect text".split()
        in_events = False
        for line in data.splitlines():
            key, _, value = line.partition(":")
            key = key.strip().lower()
            if key.startswith("["):
                in_events = key == "[events]"
            elif in_events and key == "format":
                fields = [s.strip().lower() for s in value.split(",")]
                if not {"start", "end", "text"} <= set(fields) or fields[-1] != "text":
                    raise ValueError(f"Unsupported ASS event format in {path.name}")
            elif key == "dialogue":
                event = dict(zip(fields, value.split(",", len(fields) - 1), strict=True))
                add(event["start"], event["end"], event["text"], event.get("style", "").strip())
    else:
        for block in re.split(r"\n[ \t]*\n+", data.strip()):
            if not block.strip():
                continue
            lines = block.strip().splitlines()
            if lines[0].strip().isdigit():
                lines.pop(0)
            if len(lines) < 2 or "-->" not in lines[0]:
                raise ValueError(f"Invalid SRT block {len(cues) + 1} in {path.name}")
            start, end = lines[0].split("-->", 1)
            add(start, end.split()[0], "\n".join(lines[1:]))
    if not cues:
        raise ValueError(f"No subtitle events in {path.name}")
    return sorted(cues, key=lambda c: c.start)


def alignment(reference, generated, offset_ms=None):
    """Estimate a single offset only when unique shared phrases agree."""
    def unique(cues):
        starts = defaultdict(list)
        for c in cues:
            key = title_key(c.text)
            if not c.other and len(key) >= 4:
                starts[key].append(c.start)
        return {key: times[0] for key, times in starts.items() if len(times) == 1}

    left, right = unique(reference), unique(generated)
    offsets = [right[k] - left[k] for k in left if k in right]
    median = round(statistics.median(offsets)) if offsets else 0
    close = sum(abs(n - median) <= 1000 for n in offsets)
    reliable = close >= 3 and close >= .6 * len(offsets)
    if offset_ms is None:
        offset_ms = median if reliable and abs(median) >= 250 else 0
        method = "auto" if reliable else "insufficient agreement"
    else:
        method = "manual"
    return dict(method=method, anchors=len(offsets), inliers=close,
                median_ms=median if offsets else None, offset_ms=offset_ms)


def links(left, right, offset=0, radius=NEAR_MS):
    """Return direct and near links for sorted intervals, retaining both split and merged cues."""
    direct, nearby = defaultdict(list), defaultdict(list)
    first = 0
    for c in left:
        start, end = c.start + offset, c.end + offset
        while first < len(right) and right[first].end < start - radius:
            first += 1
        i = first
        while i < len(right) and right[i].start <= end + radius:
            r = right[i]
            if r.end > start and r.start < end:
                direct[c.id].append(r)
            elif r.end >= start - radius:
                nearby[c.id].append(r)
            i += 1
    return direct, nearby


def repetitive(cues):
    """Flag runs for listening, including repetition split across adjacent cues."""
    ids = set()
    run, last, end = [], "", 0
    for c in cues:
        key = title_key(c.text)
        if key and REPEATS.search(key):
            ids.add(c.id)
        if not key or key != last or c.start - end > 1000:
            run.clear()
        run.append(c.id)
        if len(run) >= 3:
            ids.update(run[-3:])
        last, end = key, c.end
    return ids


def compare(reference, generated, source=(), *, terms=(), offset_ms=None):
    sync = alignment(reference, generated, offset_ms)
    offset = sync["offset_ms"]
    dialogue = [c for c in reference if not c.other]
    if not dialogue:
        raise ValueError("No reference dialogue after style and music exclusions")
    direct, nearby = links(dialogue, generated, offset)
    originals, _ = links(generated, source, radius=0)
    seen = Counter(c.id for matches in direct.values() for c in matches)
    repeated = repetitive(generated)
    source_repeats = repetitive(source)
    first, last = dialogue[0].start + offset, max(c.end for c in dialogue) + offset
    words = {t: title_key(t) for t in terms if title_key(t)}
    counts = {t: dict(present=0, different=0, unaligned=0) for t in words}
    rows = []
    shown, shown_source = set(), set()

    def add(ref, cues, flags, checks=None, source_only=None):
        src = [source_only] if source_only else list(dict.fromkeys(s for c in cues for s in originals[c.id]))
        shown.update(c.id for c in cues)
        shown_source.update(s.id for s in src)
        if any(c.id in repeated for c in cues) or any(s.id in source_repeats for s in src):
            flags.append("Repetition")
        rows.append(dict(time_ms=ref.start + offset if ref else (cues or src)[0].start,
                         reference=asdict(ref) if ref else None,
                         generated=[dict(asdict(c), repeated=c.id in repeated) for c in cues],
                         source=[dict(asdict(s), repeated=s.id in source_repeats) for s in src],
                         flags=flags, terms=checks or {}))

    for r in reference:
        if r.other:
            add(r, [], ["Sign or song"])
            continue
        matches = direct[r.id]
        flags = []
        if not matches:
            flags.append("Near only" if nearby[r.id] else "Reference gap")
        else:
            flags.append("Overlap")
            if len(matches) > 1:
                flags.append("Multiple outputs")
            if any(seen[c.id] > 1 for c in matches):
                flags.append("Shared output")
        expected = title_key(r.text)
        actual = "".join(title_key(c.text) for c in matches)
        checks = {}
        for t, key in words.items():
            if key in expected:
                state = "unaligned" if not matches else "present" if key in actual else "different"
                checks[t] = state
                counts[t][state] += 1
        if "different" in checks.values():
            flags.append("Term differs")
        if expected and actual == expected:
            flags.append("Same wording")
        elif (len(matches) == 1 and seen[matches[0].id] == 1 and min(len(expected), len(actual)) >= 4
              and set(expected).isdisjoint(actual)):
            flags.append("No shared characters")
        add(r, matches or nearby[r.id], flags, checks)

    for c in generated:
        if c.id in shown:
            continue
        flag = "Outside dialogue" if c.end <= first or c.start >= last else "Output only"
        add(None, [c], [flag])
    for s in source:
        if s.id not in shown_source:
            add(None, [], ["Source only"], source_only=s)
    return dict(alignment=sync, near_ms=NEAR_MS, chinese_folding=title_key("龍") == title_key("龙"),
                counts=dict(reference=len(reference), dialogue=len(dialogue), generated=len(generated),
                            source=len(source), repeated_output=len(repeated),
                            repeated_source=len(source_repeats)),
                flags=dict(Counter(flag for row in rows for flag in row["flags"])),
                terms=counts, rows=sorted(rows, key=lambda row: row["time_ms"]))


HTML = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'">
<title>Subtitle review</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#17263d;font:15px/1.5 system-ui,sans-serif}
main{max-width:1500px;margin:auto;padding:24px}h1{font-size:32px;letter-spacing:-1px;margin:0}
p{margin:5px 0 12px}summary{cursor:pointer;font-weight:650}details{margin:12px 0}
section{padding:16px;border-radius:12px;background:white;border:1px solid #dce1ec}
#filters{display:flex;gap:8px;align-items:center;flex-wrap:wrap;position:sticky;top:0;background:#f4f6fa;padding:12px 0}
select,input{font:inherit;color:inherit;padding:8px;border:1px solid #bbc7da;background:white;border-radius:7px}
input{min-width:180px;flex:1}#total{min-width:92px;color:#3c4d69;text-align:right}
table{border-collapse:collapse;width:100%;text-align:left}#grid{table-layout:fixed;background:white;border-radius:12px}
th,td{border-bottom:1px solid #dce1ec;padding:12px;vertical-align:top;overflow-wrap:anywhere}
th{background:#162945;color:white;font-weight:600}#grid th:first-child{width:19%}
tr:nth-child(even){background:#fbfcfe}td div{white-space:pre-line;font-size:16px}
small{display:block;color:#53637b;font-variant-numeric:tabular-nums;margin:2px 0}
small:not(:first-child){margin-top:8px}span{display:inline-block;font-size:12px;padding:2px 7px;border-radius:5px;
margin:2px;background:#edf1f8;color:#334969}.check{background:#ffe8d9;color:#93360c}
.good{background:#d8f2e7;color:#155947}#terms{max-width:680px}
@media(max-width:700px){main{padding:8px}#grid thead{display:none}#grid td{display:block;border:none;padding:6px 10px}
#grid td:before{content:attr(data-label);font-size:12px;color:#526277}#grid tr{border-bottom:2px solid #ccd5e5}
#filters{position:static}select{max-width:100%}#terms td,#terms th{padding:4px}}
</style>
<main>
<h1>Subtitle review</h1>
<p id="summary"></p>
<section>
<b id="findings"></b>
<p id="timing"></p>
<details><summary>Reading the comparison</summary>
<p>Each reference cue shows every generated cue with positive time overlap. Multiple outputs and shared output
mark possible splits, merges or slight timing differences. A generated cue can appear in several rows.
Source shows the saved transcript overlapping those outputs. Source only marks transcript cues that overlap no
output. All timestamps show original file times.</p>
<p>Near only means a generated cue is within 300 ms but does not overlap. A reference gap has neither.
Output only lists generated cues inside the dialogue range that appear in no reference row. Outside dialogue
covers the opening or ending. Signs and songs marked by style or music symbols are set aside on the reference side.</p>
<p>Repetition flags a sequence of one to six characters repeated at least five times or three consecutive identical
cues at most one second apart in the output or source. Check the audio for intentional repeats, effects and music.</p>
<p>No shared characters highlights one-to-one pairs where both normalized texts have at least four characters
and none in common. This is useful when comparing two translations into the same language.</p>
<p>Timing uses exact unique phrases of four or more normalized characters. At least three anchors and 60% agreement
within one second of the median are required for an automatic shift of 250 ms or more. A single offset cannot
correct scene cuts or gradual drift. Unmatched text can reflect a different edit, paraphrase, background audio or timing.</p>
<p id="fold"></p>
</details>
<details id="termPanel"><summary>Term spellings in overlapping cues</summary>
<p>Each count covers a reference cue containing the term. Different includes synonyms and transliterations.
Unaligned means there was no direct overlap. These counts guide review and do not measure translation accuracy.</p>
<table id="terms"><thead><tr><th>Term</th><th>Present</th><th>Different</th><th>Unaligned</th></tr></thead><tbody></tbody></table>
</details>
</section>
<div id="filters">
<input id="search" type="search" placeholder="Search text, cue number or time" aria-label="Search subtitles">
<select id="issue" aria-label="Filter by finding"><option value="">All findings</option></select>
<select id="word" aria-label="Filter by term"><option value="">All terms</option></select>
<b id="total" aria-live="polite"></b>
</div>
<table id="grid"><thead><tr><th>Finding</th><th>Reference</th><th>Generated</th><th id="source">Source</th></tr></thead>
<tbody></tbody></table>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
const find=s=>document.querySelector(s), data=JSON.parse(find('#data').textContent);
const a=data.alignment, n=data.counts, f=data.flags;
find('#summary').textContent=[n.reference+' reference cues',n.dialogue+' dialogue',n.generated+' generated',
  n.source+' source'].join('   ·   ');
find('#findings').textContent=[(f.Overlap||0)+' with overlap',(f['Near only']||0)+' near only',
  (f['Reference gap']||0)+' reference gaps',(f['Output only']||0)+' output only',
  (f['Outside dialogue']||0)+' outside dialogue', n.repeated_output+' repeated outputs',
  n.repeated_source+' repeated source cues'].join('   ·   ');
find('#timing').textContent='Reference shift '+a.offset_ms+' ms ('+a.method+'). '+a.inliers+' of '+a.anchors+
  ' timing anchors agree.'+(a.anchors?' Median output delay '+a.median_ms+' ms.':'');
find('#fold').textContent='Text checks ignore case, spacing and most punctuation. '+
  (data.chinese_folding?'Traditional and Simplified Chinese are compared in simplified form.':'Chinese script conversion unavailable.');
find('#source').hidden=!n.source;
const issue=find('#issue'), word=find('#word'), search=find('#search');
for(const [flag,count] of Object.entries(f))issue.add(new Option(flag+'  ('+count+')',flag));
find('#termPanel').hidden=!Object.keys(data.terms).length;
word.hidden=find('#termPanel').hidden;
for(const [term,counts] of Object.entries(data.terms)){
  const tr=find('#terms tbody').insertRow();
  for(const value of [term,counts.present,counts.different,counts.unaligned])tr.insertCell().textContent=value;
  word.add(new Option(term,term));
}
function stamp(ms){
  return [Math.floor(ms/3600000), Math.floor(ms/60000)%60, Math.floor(ms/1000)%60]
   .map(x=>String(x).padStart(2,'0')).join(':')+'.'+String(ms%1000).padStart(3,'0');
}
const body=find('#grid tbody');
function append(parent,tag,text,kind=''){
  const node=document.createElement(tag);node.textContent=text;node.className=kind;parent.append(node);
}
function column(tr,label,cues){
  const cell=tr.insertCell();cell.dataset.label=label;
  for(const cue of cues){
    append(cell,'small','#'+cue.id+'   '+stamp(cue.start)+' – '+stamp(cue.end)+'  '+cue.style+
      (cue.repeated?' · Repetition':''));
    append(cell,'div',cue.text);
  }
  if(!cues.length)append(cell,'small','—');
}
const rows=data.rows.map(r=>{
  const tr=body.insertRow(), cell=tr.insertCell();
  for(const flag of r.flags){
    const kind=['Reference gap','Term differs','Repetition','Output only'].includes(flag)?'check':flag=='Same wording'?'good':'';
    append(cell,'span',flag,kind);
  }
  for(const [term,status] of Object.entries(r.terms))append(cell,'small',term+' · '+status);
  column(tr,'Reference',r.reference?[r.reference]:[]);
  column(tr,'Generated',r.generated);
  if(n.source)column(tr,'Source',r.source);
  return {tr,r,text:tr.textContent.toLowerCase()};
});
function filter(){
  const needle=search.value.trim().toLowerCase();
  let count=0;
  for(const {tr,r,text} of rows){
    tr.hidden=!(text.includes(needle)&&(!issue.value||r.flags.includes(issue.value))&&
      (!word.value||Object.hasOwn(r.terms,word.value)));
    if(!tr.hidden)count++;
  }
  find('#total').textContent=count+(count===1?' row':' rows');
}
for(const el of [issue,search,word])el.addEventListener('input',filter);
filter();
</script>
</html>"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path, help="Reference ASS, SSA or SRT")
    parser.add_argument("generated", type=Path, help="Generated ASS, SSA or SRT")
    parser.add_argument("--source", type=Path, help="Optional source-language subtitles on the generated timeline")
    parser.add_argument("--out", type=Path, required=True, help="Directory for index.html and comparison.json")
    parser.add_argument("--offset-ms", type=int, help="Force a signed shift of the reference timeline in milliseconds")
    parser.add_argument("--other-style", action="append", default=[], help="Additional ASS sign or song style (repeatable)")
    parser.add_argument("--term", action="append", default=[], help="Reference term to check for spelling consistency (repeatable)")
    args = parser.parse_args(argv)
    html = args.out / "index.html"
    machine = args.out / "comparison.json"
    for path in (args.reference, args.generated, args.source):
        if path and any(p.exists() and p.samefile(path) for p in (html, machine)):
            parser.error("Choose an output directory separate from the input files")
    report = compare(read_cues(args.reference, args.other_style), read_cues(args.generated),
                     read_cues(args.source) if args.source else (), terms=args.term, offset_ms=args.offset_ms)
    data = json.dumps(report, ensure_ascii=False)
    args.out.mkdir(parents=True, exist_ok=True)
    machine.write_text(data, encoding="utf-8")
    html.write_text(HTML.replace("__DATA__", data.replace("<", "\\u003c")), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

