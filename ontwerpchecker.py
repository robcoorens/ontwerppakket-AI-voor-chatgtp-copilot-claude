#!/usr/bin/env python3
"""
ontwerpchecker.py - voorbereiding + (optionele) review van grote secundaire
ontwerppakketten. Pure-Python motor op basis van PyMuPDF (geen externe
programma's nodig), zodat de tool tot een zelfstandige .exe te bundelen is.

Subcommando's:  triage | prepare | review | all
Zie README.md.  De webapp (webapp.py) roept do_prepare rechtstreeks aan.
"""
from __future__ import annotations
import argparse, glob, json, math, os, re, shutil, sys, textwrap
from pathlib import Path

try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

DEFAULTS = {
    "max_file_mb": 28.0,
    "max_pages_per_pdf": 100,
    "max_files_per_chat": 20,
    "context_tokens": 200_000,
    "klassiek_drempel": 300,
    "raster_dpi": 100,
    "max_raster_pages": 60,
    "max_upload_files": 20,        # Claude.ai: max bestanden per gesprek
    "upload_chars_per_file": 500_000,
}

KEY_TERMS = [
    "grondschema", "uitschakelmatrix", "uitschakel", "functieschema", "vergrendel",
    "beveiliging", "stroomcircuit", "spanningscircuit", "stroom-", "spanning",
    "ct", "vt", "overdracht", "inschakeling", "klemmenstrook", "kastenbouw",
]


# --------------------------------------------------------------- infrastructuur
def app_dir():
    """Map met de meegeleverde bestanden (methodiek/, web/), ook in een .exe."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def die(msg, code=1):
    print(f"\nFOUT: {msg}", file=sys.stderr)
    sys.exit(code)


def need_fitz():
    if fitz is None:
        die("PyMuPDF ontbreekt. Installeer met:  pip install PyMuPDF")


def human_mb(path):
    return os.path.getsize(path) / (1024 * 1024)


def est_tokens(chars):
    return int(chars / 4)


def load_pages(txt_path):
    with open(txt_path, encoding="utf-8", errors="replace") as f:
        return f.read().split("\f")


# --------------------------------------------------------------- inventarisatie
def _page_size_label(page):
    w, h = page.rect.width, page.rect.height
    a = {"A4": (595, 842), "A3": (842, 1191), "A2": (1191, 1684),
         "A1": (1684, 2384), "A0": (2384, 3370)}
    lo, hi = sorted((w, h))
    for name, (aw, ah) in a.items():
        if abs(lo - aw) < 12 and abs(hi - ah) < 12:
            return f"{w:.0f} x {h:.0f} pts ({name})"
    return f"{w:.0f} x {h:.0f} pts"


def inventory(in_dir, cfg):
    need_fitz()
    pdfs = sorted(glob.glob(os.path.join(in_dir, "*.pdf")) +
                  glob.glob(os.path.join(in_dir, "*.PDF")))
    if not pdfs:
        die(f"Geen PDF's gevonden in {in_dir}")
    items, total = [], 0
    for pdf in pdfs:
        d = fitz.open(pdf)
        pages = d.page_count
        size = _page_size_label(d[0]) if pages else "?"
        sample = min(pages, 12)
        txt = sum(len(d[i].get_text("text")) for i in range(sample))
        has_text = (txt / max(1, sample)) > 40
        outline = len(d.get_toc())
        d.close()
        total += pages
        items.append({"path": pdf, "name": os.path.basename(pdf), "pages": pages,
                      "mb": round(human_mb(pdf), 1), "page_size": size,
                      "has_text": has_text, "outline": outline})
    mode = "klassiek" if total <= cfg["klassiek_drempel"] else "grootschalig"
    return {"pdfs": items, "total_pages": total, "mode": mode}


def decide_strategy(inv, cfg):
    per = []
    for it in inv["pdfs"]:
        r = []
        if it["pages"] > cfg["max_pages_per_pdf"]:
            r.append(f"{it['pages']} pagina's > {cfg['max_pages_per_pdf']} (PDF-limiet)")
        if it["mb"] > cfg["max_file_mb"]:
            r.append(f"{it['mb']} MB > {cfg['max_file_mb']} MB")
        if not it["has_text"]:
            r.append("geen tekstlaag (gescand -> OCR nodig)")
        per.append({**it, "direct_upload": not r, "redenen": r})
    n_direct = sum(1 for p in per if p["direct_upload"])
    est = est_tokens(inv["total_pages"] * 1800)
    if inv["mode"] == "klassiek" and n_direct == len(per):
        approach = "direct"
    elif est > cfg["context_tokens"] * 0.6 or inv["total_pages"] > 1500:
        approach = "veld_voor_veld"
    else:
        approach = "tekstpakket"
    return {"per_pdf": per, "n_direct": n_direct, "n_split": len(per) - n_direct,
            "approach": approach, "est_corpus_tokens": est}


def render_triage(inv, strat, cfg):
    L, w = [], None
    out = []
    def w(s): out.append(s)
    w("# Triagerapport - secundair ontwerppakket\n")
    w(f"- Bestanden: **{len(inv['pdfs'])}**")
    w(f"- Pagina's totaal: **{inv['total_pages']}**")
    w(f"- Modus: **{inv['mode'].upper()}**")
    w(f"- Geschat tekstcorpus: ~{strat['est_corpus_tokens']:,} tokens "
      f"(context ~{cfg['context_tokens']:,})\n")
    w("## Per bestand\n")
    w("| Bestand | Pag. | MB | Tekstlaag | Outline | Direct? | Reden |")
    w("|---|---:|---:|:--:|---:|:--:|---|")
    for p in strat["per_pdf"]:
        w(f"| {p['name']} | {p['pages']} | {p['mb']} | "
          f"{'ja' if p['has_text'] else 'NEE'} | {p['outline']} | "
          f"{'ja' if p['direct_upload'] else 'nee'} | {'; '.join(p['redenen']) or '-'} |")
    w("\n## Aanbevolen aanpak\n")
    if strat["approach"] == "direct":
        w("**Direct uploaden.** Upload de PDF's rechtstreeks en roep de methodiek aan.")
    elif strat["approach"] == "tekstpakket":
        w("**Tekstpakket + steekproef.** Te groot als PDF, maar tekst + outline + "
          "sleutelpagina's passen vermoedelijk in een gesprek. Draai `prepare`.")
    else:
        w("**Veld-voor-veld / via API.** Corpus overschrijdt de context. Review per "
          "veld of laat `review` automatisch chunken (map-reduce).")
    scanned = [p["name"] for p in strat["per_pdf"] if not p["has_text"]]
    if scanned:
        w(f"\n- LET OP geen tekstlaag in: {', '.join(scanned)} -> OCR nodig vooraf.")
    return "\n".join(out)


# --------------------------------------------------------------- scans
def run_scans(corpus, all_pages):
    out = []
    def w(s): out.append(s)
    w("# Geautomatiseerde scans (tekstlaag)\n")
    volts = sorted(set(re.findall(r"\b(\d{2,3})\s?kV\b", corpus)), key=int)
    w(f"## Spanningsniveaus\n- kV-niveaus: {volts}\n")
    w("## Statusvlaggen")
    for term in ["Definitief", "Concept", "Voorlopig", "Ter Acceptatie", "Vervallen"]:
        hits = [(f, pg) for f, pg, p in all_pages if term in p]
        if hits:
            sample = ", ".join(f"{f}:p{pg}" for f, pg in hits[:6])
            w(f"- **{term}**: {len(hits)} pagina's (bv. {sample})")
    w("")
    w("## Open punten / opsteller-notities (uniek, eerste 40)")
    seen = set()
    flag = re.compile(r"nog niet|wordt .* aangepast|nog te |dient nog|verwijderd|"
                      r"toegevoegd|gecontroleerd", re.I)
    for f, pg, p in all_pages:
        for line in p.splitlines():
            l = re.sub(r"\s{2,}", " ", line.strip())
            m = re.match(r"^(0?\d{1,2})\s+(\d+\.\d+)\s+(.{15,})$", l)
            if m and flag.search(m.group(3)):
                key = m.group(3)[:60]
                if key not in seen:
                    seen.add(key)
                    w(f"- {f} p{pg} [{m.group(2)}] {m.group(3)[:130]}")
            if len(seen) >= 40:
                break
    w("")
    docnums = sorted(set(re.findall(r"\b\d{4,6}-\d{2}-\d{4,5}\b", corpus)))
    urls = sorted(set(re.findall(r"https?://\S+", corpus)))
    w("## Verwijzingen (mogelijk niet-aangeleverd)")
    w(f"- {len(docnums)} unieke documentnummers aangehaald.")
    for u in urls[:8]:
        w(f"    - {u[:90]}")
    w("")
    di = set(re.findall(r"\bDI_\d{3}_\d{3}\b", corpus))
    do = set(re.findall(r"\bDO_\d{3}_\d{3}\b", corpus))
    ai = set(re.findall(r"\bAI_\d{3}_\d{3}\b", corpus))
    w("## Signaalinventaris")
    w(f"- DI={len(di)}  DO={len(do)}  AI={len(ai)}  totaal uniek={len(di|do|ai)}\n")
    dates = sorted(set(re.findall(r"\b\d{1,2}-\d{1,2}-20\d{2}\b", corpus)))
    w("## Data-aanduidingen")
    w(f"- {len(dates)} unieke data; bereik {dates[0] if dates else '-'} .. "
      f"{dates[-1] if dates else '-'}")
    return "\n".join(out)


# --------------------------------------------------------------- prepare
def select_key_pages(toc):
    chosen, seen = [], set()
    for level, title, pg in toc:
        if pg and pg > 0 and any(t in title.lower() for t in KEY_TERMS):
            if pg not in seen:
                seen.add(pg)
                chosen.append((pg, title))
    return chosen


def do_prepare(in_dir, out_dir, cfg, emit=print):
    """Bouwt het review_pakket. emit(str) ontvangt voortgangsregels."""
    need_fitz()
    os.makedirs(out_dir, exist_ok=True)
    for sub in ("corpus", "outline", "scans", "split"):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)

    inv = inventory(in_dir, cfg)
    strat = decide_strategy(inv, cfg)
    emit(f"Modus: {inv['mode']} | {inv['total_pages']} pagina's | aanpak: {strat['approach']}")

    all_pages, key_global = [], []
    for idx, it in enumerate(inv["pdfs"], 1):
        emit(f"[{idx}/{len(inv['pdfs'])}] {it['name']} - tekst + outline ...")
        d = fitz.open(it["path"])
        # tekst (form-feed tussen pagina's)
        txt_path = os.path.join(out_dir, "corpus", f"deel_{idx}.txt")
        with open(txt_path, "w", encoding="utf-8") as fo:
            for pi in range(d.page_count):
                t = d[pi].get_text("text")
                all_pages.append((f"deel_{idx}", pi + 1, t))
                fo.write(t)
                if pi < d.page_count - 1:
                    fo.write("\f")
        # outline
        toc = d.get_toc()
        with open(os.path.join(out_dir, "outline", f"outline_deel_{idx}.txt"),
                  "w", encoding="utf-8") as fo:
            for level, title, pg in toc:
                fo.write(f"{'  '*(level-1)}[{pg}] {title}\n")
        # sleutelpagina's rasteren
        budget = cfg["max_raster_pages"] - len(key_global)
        for pg, title in select_key_pages(toc)[:max(0, budget)]:
            try:
                pix = d[pg - 1].get_pixmap(dpi=cfg["raster_dpi"])
                pix.save(os.path.join(out_dir, "scans", f"deel{idx}_p{pg}.jpg"))
                key_global.append({"deel": idx, "page": pg, "titel": title})
            except Exception as e:
                emit(f"     raster p{pg} mislukt: {e}")
        # splitsen indien nodig
        if not strat["per_pdf"][idx - 1]["direct_upload"]:
            emit(f"     splitsen in brokken <= {cfg['max_pages_per_pdf']} pagina's ...")
            n = d.page_count
            for start in range(0, n, cfg["max_pages_per_pdf"]):
                end = min(start + cfg["max_pages_per_pdf"], n)
                outd = fitz.open()
                outd.insert_pdf(d, from_page=start, to_page=end - 1)
                base = Path(it["name"]).stem
                outd.save(os.path.join(out_dir, "split", f"{base}__p{start+1}-{end}.pdf"))
                outd.close()
        d.close()

    corpus = "\n".join(p for _, _, p in all_pages)
    with open(os.path.join(out_dir, "SCANS.md"), "w", encoding="utf-8") as f:
        f.write(run_scans(corpus, all_pages))
    with open(os.path.join(out_dir, "00_TRIAGE.md"), "w", encoding="utf-8") as f:
        f.write(render_triage(inv, strat, cfg))
    _write_manifest(out_dir, inv, strat, key_global, cfg)
    emit(f"Klaar. Pakket: {out_dir}  ({len(all_pages)} pagina's, "
         f"{len(key_global)} sleutelpagina's)")
    bundle = do_bundle(out_dir, cfg, emit=emit)
    return {"total_pages": inv["total_pages"], "mode": inv["mode"],
            "approach": strat["approach"], "key_pages": len(key_global),
            "bundle": bundle}


def _write_manifest(out_dir, inv, strat, key_pages, cfg):
    L = []
    def w(s): L.append(s)
    w("# MANIFEST - hoe gebruik je dit review_pakket\n")
    w(f"Aanpak: **{strat['approach']}** - {inv['total_pages']} pagina's - modus {inv['mode']}\n")
    w("## Inhoud")
    w("- `corpus/deel_N.txt` - tekstlaag per PDF")
    w("- `outline/outline_deel_N.txt` - veld-/documenttype-register met paginanummers")
    w(f"- `scans/` - {len(key_pages)} gerasterde sleutelpagina's")
    w("- `split/` - PDF's in upload-bare brokken (indien nodig)")
    w("- `SCANS.md` - geautomatiseerde tekstbevindingen\n")
    w(f"## Voorbeeldopdracht voor {cfg.get('ai_label') or 'je AI-chat'}")
    w("> Je bent ontwerpverificateur secundair. Gebruik de meegeleverde methodiek. "
      "Beoordeel uitsluitend op de aangeleverde stukken, geef nooit \"Voldoet\" zonder "
      "herleidbaar bewijs, en lever bevindingenregister + dekkingsverantwoording + "
      "vrijgaveadvies, met verwijzing naar deel/pagina/blad/revisie.")
    with open(os.path.join(out_dir, "MANIFEST.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L))


# --------------------------------------------------------------- bundle (<= N upload-bestanden)
def _read(p):
    return Path(p).read_text(encoding="utf-8", errors="replace") if os.path.isfile(p) else ""


def _pack_blocks(blocks, n_files):
    """Verdeel (label, tekst)-blokken over n_files bestanden, gebalanceerd op grootte."""
    total = sum(len(b) for _, b in blocks)
    target = max(1, math.ceil(total / n_files))
    files, cur, size = [], [], 0
    for label, content in blocks:
        if cur and size + len(content) > target and len(files) < n_files - 1:
            files.append(cur); cur, size = [], 0
        cur.append((label, content)); size += len(content)
    if cur:
        files.append(cur)
    return files


def do_bundle(pakket, cfg, emit=print, max_files=None):
    """Vouwt review_pakket samen tot <= max_files upload-bare bestanden in pakket/upload/."""
    need_fitz()
    max_files = int(max_files or cfg.get("max_upload_files", 20))
    if max_files < 3:
        max_files = 3
    up = os.path.join(pakket, "upload")
    shutil.rmtree(up, ignore_errors=True)
    os.makedirs(up)

    # --- vaste bestanden: leesmij (triage + manifest) en scanbevindingen ---
    ai = cfg.get("ai_label") or "je AI-chat"
    leesmij = ("# Upload-pakket voor " + ai + "\n\nUpload alle bestanden in deze map (`upload/`) "
               "in EEN " + ai + "-gesprek en geef de opdracht uit de manifest hieronder. De tekst van "
               "alle delen is samengevoegd in de `tekst_*.md`-bestanden (met outline per deel); "
               "de sleutelpagina's staan gebundeld in `sleutelpaginas*.pdf`.\n\n"
               "---\n\n" + _read(os.path.join(pakket, "MANIFEST.md")) +
               "\n\n---\n\n" + _read(os.path.join(pakket, "00_TRIAGE.md")))
    methodiek = load_methodiek()
    if methodiek:
        leesmij += "\n\n---\n\n# Methodiek voor de beoordeling\n" + methodiek
    Path(os.path.join(up, "01_LEESMIJ.md")).write_text(leesmij, encoding="utf-8")
    overhead = 1
    if os.path.isfile(os.path.join(pakket, "SCANS.md")):
        shutil.copyfile(os.path.join(pakket, "SCANS.md"), os.path.join(up, "02_SCANS.md"))
        overhead += 1

    # --- sleutelpagina's bundelen tot PDF('s) van <= max_pages_per_pdf pagina's ---
    imgs = sorted(glob.glob(os.path.join(pakket, "scans", "*.jpg")) +
                  glob.glob(os.path.join(pakket, "scans", "*.png")))
    per_pdf = cfg["max_pages_per_pdf"]
    scan_pdfs = 0
    for gi, start in enumerate(range(0, len(imgs), per_pdf), 1):
        group = imgs[start:start + per_pdf]
        doc = fitz.open()
        for ip in group:
            im = fitz.open(ip)
            doc.insert_pdf(fitz.open("pdf", im.convert_to_pdf()))
            im.close()
        name = "03_sleutelpaginas.pdf" if len(imgs) <= per_pdf else f"03_sleutelpaginas_{gi}.pdf"
        doc.save(os.path.join(up, name)); doc.close()
        scan_pdfs += 1
    overhead += scan_pdfs

    # --- tekst + outline samenvoegen en over de resterende slots verdelen ---
    text_slots = max(1, max_files - overhead)
    blocks = []
    for txt in sorted(glob.glob(os.path.join(pakket, "corpus", "deel_*.txt"))):
        deel = os.path.splitext(os.path.basename(txt))[0]
        outline = _read(os.path.join(pakket, "outline", f"outline_{deel}.txt"))
        blocks.append((deel + ":outline",
                       f"\n\n########## {deel} ##########\n### OUTLINE\n{outline}\n### TEKST\n"))
        for pi, page in enumerate(load_pages(txt), 1):
            blocks.append((f"{deel}:p{pi}", f"\n--- {deel} pagina {pi} ---\n{page}"))

    total_chars = sum(len(b) for _, b in blocks)
    budget = cfg.get("upload_chars_per_file", 500_000)
    n_by_budget = max(1, math.ceil(total_chars / budget))
    n_files = min(text_slots, n_by_budget)
    warn = n_by_budget > text_slots

    packed = _pack_blocks(blocks, n_files)
    width = max(2, len(str(len(packed))))
    for i, grp in enumerate(packed, 1):
        body = "".join(c for _, c in grp)
        Path(os.path.join(up, f"tekst_{str(i).zfill(width)}.md")).write_text(body, encoding="utf-8")

    n_total = len([f for f in os.listdir(up)])
    est = est_tokens(total_chars)
    emit(f"Upload-bundel: {n_total} bestand(en) in {up} (limiet {max_files}).")
    emit(f"  tekst {n_files} bestand(en), scans {scan_pdfs} PDF, ~{est:,} tokens tekst.")
    if warn:
        emit(f"  LET OP: de tekst (~{est:,} tokens) is groter dan {n_files} x {budget//1000}k "
             "tekens; deze past waarschijnlijk niet in EEN gesprek (contextvenster). "
             "Overweeg veld-voor-veld uploaden of de API-review.")
    return {"upload_dir": up, "n_files": n_total, "text_files": n_files,
            "scan_pdfs": scan_pdfs, "est_tokens": est, "fits_context_warning": warn,
            "max_files": max_files}


# --------------------------------------------------------------- methodiek
def load_methodiek(base=None):
    md_dir = os.path.join(base or app_dir(), "methodiek")
    if not os.path.isdir(md_dir):
        return ""
    parts = []
    for name in sorted(os.listdir(md_dir)):
        if name.endswith(".md"):
            with open(os.path.join(md_dir, name), encoding="utf-8") as f:
                parts.append(f"\n\n===== {name} =====\n\n" + f.read())
    return "".join(parts)

# --------------------------------------------------------------- CLI
def make_cfg(args):
    cfg = dict(DEFAULTS)
    for k in ("max_file_mb", "max_pages_per_pdf", "raster_dpi", "max_raster_pages",
              "max_upload_files"):
        v = getattr(args, k, None)
        if v is not None:
            cfg[k] = v
    return cfg


def cmd_triage(args):
    cfg = make_cfg(args)
    inv = inventory(args.in_dir, cfg)
    rep = render_triage(inv, decide_strategy(inv, cfg), cfg)
    print("\n" + rep + "\n")
    if getattr(args, "out", None):
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        Path(args.out).write_text(rep, encoding="utf-8")


def cmd_prepare(args):
    do_prepare(args.in_dir, args.out, make_cfg(args))


def cmd_bundle(args):
    do_bundle(args.pakket, dict(DEFAULTS), max_files=args.max_upload_files)


def build_parser():
    ap = argparse.ArgumentParser(description="Voorbereiding van secundaire ontwerppakketten voor review in Claude/ChatGPT/Copilot.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--in", dest="in_dir", default="./pdfs")
        p.add_argument("--max-file-mb", type=float, dest="max_file_mb")
        p.add_argument("--max-pages-per-pdf", type=int, dest="max_pages_per_pdf")
        p.add_argument("--raster-dpi", type=int, dest="raster_dpi")
        p.add_argument("--max-raster-pages", type=int, dest="max_raster_pages")
        p.add_argument("--max-upload-files", type=int, dest="max_upload_files")

    p1 = sub.add_parser("triage"); common(p1)
    p1.add_argument("--out"); p1.set_defaults(func=cmd_triage)
    p2 = sub.add_parser("prepare"); common(p2)
    p2.add_argument("--out", default="./review_pakket"); p2.set_defaults(func=cmd_prepare)
    pb = sub.add_parser("bundle")
    pb.add_argument("--pakket", default="./review_pakket")
    pb.add_argument("--max-upload-files", type=int, dest="max_upload_files", default=20)
    pb.set_defaults(func=cmd_bundle)
    return ap


def main():
    if len(sys.argv) == 1:
        print(textwrap.dedent("""
            Ontwerpchecker - gebruik:
              python ontwerpchecker.py triage  --in ./pdfs
              python ontwerpchecker.py prepare --in ./pdfs --out ./review_pakket
              python ontwerpchecker.py bundle  --pakket ./review_pakket --max-upload-files 20
            Of start het bedieningspaneel:  python webapp.py
        """))
        return
    args = build_parser().parse_args()
    if not getattr(args, "cmd", None):
        build_parser().print_help(); return
    args.func(args)


if __name__ == "__main__":
    main()
