#!/usr/bin/env python3
"""Read a .drawio and describe it as structured Markdown.

The inverse of the skill's generators: instead of data -> diagram, this turns a
diagram -> documentation. It lists the components (grouped by their container /
swimlane / tier), the relations between them (edge labels become the relation
verb), and a per-page breakdown for multi-page files (e.g. a C4 model). Handy
for dropping an architecture summary into a README or PR, or for a text-only
description of a diagram someone handed you.

  python3 explain.py architecture.drawio            # Markdown to stdout
  python3 explain.py c4.drawio -o architecture.md

Components are the leaf vertices; a vertex that contains others is treated as a
container and becomes a grouping heading. Relations read `source -> target`,
annotated with the edge label when present. A handful of common shapes are
named (data store, actor, decision, queue, cloud, and AWS/Azure/GCP/Kubernetes
vendor icons). UserObject/object wrappers are unwrapped; compressed pages are
reported but cannot be described (this skill always writes uncompressed XML).

Usage: python3 explain.py <file.drawio> [-o out.md]
"""
import argparse
import html
import os
import re
import sys
import xml.etree.ElementTree as ET

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from validate import is_undirected_dashed_edge, resolve_edge_flow

# style fragment -> human noun. First match wins; order matters (specific first).
SHAPE_TYPES = [
    ("mxgraph.aws", "AWS"), ("img/lib/azure", "Azure"), ("mxgraph.gcp", "GCP"),
    ("mxgraph.kubernetes", "Kubernetes"), ("umlActor", "actor"), ("shape=actor", "actor"),
    ("mxgraph.flowchart.terminator", "terminator"),
    ("mxgraph.flowchart.decision", "decision"),
    ("mxgraph.flowchart.database", "database"),
    ("mxgraph.flowchart.direct_data", "direct data storage"),
    ("mxgraph.flowchart.stored_data", "stored data"),
    ("mxgraph.flowchart.sequential_data", "sequential storage"),
    ("mxgraph.flowchart.multi-document", "multi-document"),
    ("mxgraph.flowchart.document", "document"),
    ("mxgraph.flowchart.data", "data I/O"),
    ("mxgraph.flowchart.on-page_reference", "on-page connector"),
    ("mxgraph.flowchart.loop_limit", "loop limit"),
    ("mxgraph.flowchart.delay", "delay"),
    ("mxgraph.flowchart.display", "display"),
    ("mxgraph.flowchart.parallel_mode", "parallel mode"),
    ("mxgraph.flowchart.annotation", "annotation"),
    ("shape=parallelogram", "data I/O"),
    ("shape=internalStorage", "internal storage"),
    ("shape=manualInput", "manual input"),
    ("shape=trapezoid", "manual operation"),
    ("shape=offPageConnector", "off-page connector"),
    ("shape=cylinder", "data store"), ("shape=datastore", "data store"),
    ("shape=cloud", "cloud"), ("rhombus", "decision"), ("mscae", "Azure"),
    ("shape=process", "predefined process"),
    ("shape=hexagon", "preparation"),
]


def clean(text):
    """Strip HTML tags/entities draw.io stores in labels; collapse whitespace."""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _is_chrome_or_annotation(cid, style):
    st_l = (style or "").lower()
    cid_l = (cid or "").lower()
    if cid_l.startswith(("title", "subtitle", "header", "legend", "footer", "badge", "meta")):
        return True
    if "text;" in st_l or st_l.startswith("text;") or ("fillcolor=none" in st_l and "strokecolor=none" in st_l):
        return True
    if "mxgraph.flowchart.annotation" in st_l or "shape=note" in st_l:
        return True
    return False


def shape_of(style, label=""):
    st = style or ""
    if "shape=hexagon" in st:
        lbl_l = (label or "").lower()
        if any(k in lbl_l for k in ("queue", "kafka", "rabbit", "pubsub", "sqs")):
            return "queue"
        return "preparation"
    for frag, noun in SHAPE_TYPES:
        if frag in st:
            return noun
    return None


def cells_of(page):
    """[(cell, id, label)] for a page, unwrapping UserObject/object wrappers."""
    model = page.find("mxGraphModel")
    root = model.find("root") if model is not None else None
    if root is None:
        return None                                    # compressed / empty page
    out = []
    for child in root:
        if child.tag == "mxCell":
            out.append((child, child.get("id"), clean(child.get("value"))))
        elif child.tag in ("UserObject", "object"):
            inner = child.find("mxCell")
            if inner is not None:
                inner.set("id", child.get("id", ""))
                out.append((inner, child.get("id"),
                            clean(child.get("label") or child.get("value"))))
    return out


def describe_page(page):
    """Markdown body lines for one <diagram> page (no page heading)."""
    cells = cells_of(page)
    if cells is None:
        return ["_(compressed page — cannot describe)_"]
    label = {cid: lbl for _, cid, lbl in cells}
    style = {cid: (c.get("style") or "") for c, cid, _ in cells}
    parents = {c.get("parent") for c, _, _ in cells if c.get("parent")}

    vertices = [(c, cid) for c, cid, _ in cells if c.get("vertex") == "1"]
    containers = {cid for c, cid in vertices if cid in parents}   # holds other cells
    leaves = [(c, cid) for c, cid in vertices
              if cid not in containers
              and "edgeLabel" not in style.get(cid, "")
              and not _is_chrome_or_annotation(cid, style.get(cid, ""))]
    leaf_ids = {cid for _, cid in leaves}

    # Group leaves by their container's label (else "Ungrouped").
    groups, order = {}, []
    for c, cid in leaves:
        parent = c.get("parent")
        gname = label.get(parent) or "" if parent in containers else ""
        gname = gname or "Ungrouped"
        if gname not in groups:
            groups[gname] = []
            order.append(gname)
        name = label.get(cid) or f"(unlabeled {cid})"
        typ = shape_of(style.get(cid, ""), name)
        groups[gname].append(f"{name}" + (f" _{typ}_" if typ else ""))

    lines = [f"### Components ({len(leaves)})", ""]
    single = len(order) == 1 and order[0] == "Ungrouped"
    for gname in order:
        if not single:
            lines.append(f"- **{gname}**")
            lines += [f"  - {item}" for item in groups[gname]]
        else:
            lines += [f"- {item}" for item in groups[gname]]
    lines.append("")

    edges = [c for c, _, _ in cells if c.get("edge") == "1"]
    rels = []
    for e in edges:
        est = e.get("style") or ""
        if is_undirected_dashed_edge(est):
            continue
        src_id, tgt_id = e.get("source"), e.get("target")
        if src_id not in leaf_ids or tgt_id not in leaf_ids:
            continue
        fsrc, ftgt, is_bidi = resolve_edge_flow(est, src_id, tgt_id)
        s, t = label.get(fsrc), label.get(ftgt)
        if not s or not t:                             # dangling endpoint — skip
            continue
        verb = clean(e.get("value"))
        if is_bidi:
            rels.append(f"- {s} ←{verb}→ {t}" if verb else f"- {s} ↔ {t}")
        else:
            rels.append(f"- {s} —{verb}→ {t}" if verb else f"- {s} → {t}")
    lines.append(f"### Relations ({len(rels)})")
    lines.append("")
    lines += rels or ["_(none)_"]
    lines.append("")
    return lines


def main():
    ap = argparse.ArgumentParser(description="Describe a .drawio diagram as Markdown.")
    ap.add_argument("file")
    ap.add_argument("-o", "--output", help="output Markdown path (default: stdout)")
    args = ap.parse_args()
    try:
        tree = ET.parse(args.file)
    except (ET.ParseError, OSError) as exc:
        sys.exit(f"error: cannot parse {args.file}: {exc}")
    pages = tree.getroot().findall("diagram") or [tree.getroot()]

    title = args.file.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    lines = [f"# {title}", ""]
    for i, page in enumerate(pages, 1):
        name = page.get("name")
        if len(pages) > 1:
            lines.append(f"## Page {i}: {name}" if name else f"## Page {i}")
            lines.append("")
        lines += describe_page(page)

    text = "\n".join(lines).rstrip() + "\n"
    if args.output:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as exc:
            sys.exit(f"error: cannot write {args.output}: {exc}")
        sys.stderr.write(f"wrote {args.output}\n")
    else:
        if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
