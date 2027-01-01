#!/usr/bin/env python3
"""scripts/build_tool_directory.py

Generates the interactive HTML tool directory (`tools.html`) from
`tools_catalog.toml`, and verifies that runnable scripts in the repository are
catalogued and in sync.

Usage:
    build_tool_directory.py
    build_tool_directory.py --check
    build_tool_directory.py --dry-run
"""

import argparse
import html
from pathlib import Path
import subprocess
import sys
import tomllib
from typing import Any, Dict, List, Optional, Set

VERSION = "1.1.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG = REPO_ROOT / "tools_catalog.toml"
DEFAULT_OUTPUT = REPO_ROOT / "tools.html"
SCRIPT_SUFFIXES = {".py", ".sh", ".ps1"}


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Build or validate the interactive HTML tool directory.",
        epilog="Examples:\n"
               "  build_tool_directory.py          # write tools.html\n"
               "  build_tool_directory.py --check  # exit non-zero if out of date",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version",
                        version=f"%(prog)s {VERSION}")
    parser.add_argument("--root", type=Path, default=REPO_ROOT,
                        help="Repo to index (default: this one)")
    parser.add_argument("--catalog", type=Path,
                        help="Path to tools_catalog.toml (default: in --root)")
    parser.add_argument("-o", "--output", type=Path,
                        help="Path to output HTML file (default: in --root)")
    parser.add_argument("--check", action="store_true",
                        help="Verify catalog links, coverage, and HTML freshness")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Render and validate without writing output")
    return parser


def load_catalog(path: Path) -> Dict[str, Any]:
    """Loads and parses the TOML catalog file."""
    return tomllib.loads(path.read_text(encoding="utf-8"))


def find_uncatalogued_scripts(
    repo_root: Path,
    catalog: Dict[str, Any],
) -> List[str]:
    """Returns runnable script paths missing from the catalog.

    The folders searched are `meta.folders`, by default the root and
    `scripts/`.
    """
    covered: Set[str] = set()
    for tool in catalog.get("tool", []):
        covered.add(tool["path"])
        for rel in tool.get("related", []):
            covered.add(rel)

    candidates: List[Path] = []
    for name in catalog.get("meta", {}).get("folders", [".", "scripts"]):
        folder = repo_root / name
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir()):
            if not entry.is_file() or entry.is_symlink():
                continue
            if entry.suffix not in SCRIPT_SUFFIXES:
                continue
            name = entry.name
            if name.startswith("test_") or name in ("conftest.py", "__init__.py"):
                continue
            candidates.append(entry)

    missing: List[str] = []
    for path in candidates:
        rel = path.relative_to(repo_root).as_posix()
        if rel not in covered:
            missing.append(rel)
    return [rel for rel in missing if not _ignored(repo_root, rel)]


def _ignored(repo_root: Path, rel: str) -> bool:
    """True when git ignores the file, so it is local scratch."""
    result = subprocess.run(["git", "-C", str(repo_root), "check-ignore", "-q",
                             rel], capture_output=True, check=False)
    return result.returncode == 0


def validate_catalog(repo_root: Path, catalog: Dict[str, Any]) -> List[str]:
    """Validates topic references, duplicate IDs, and referenced file paths."""
    errors: List[str] = []
    topics = {t["id"] for t in catalog.get("topic", [])}
    seen_ids: Set[str] = set()

    for tool in catalog.get("tool", []):
        tid = tool.get("id", "<missing>")
        if tid in seen_ids:
            errors.append(f"duplicate tool id: {tid}")
        seen_ids.add(tid)
        if tool.get("topic") not in topics:
            errors.append(f"{tid}: unknown topic {tool.get('topic')!r}")
        for field in ("path", "doc"):
            rel = tool.get(field)
            if rel and not (repo_root / rel).exists():
                errors.append(f"{tid}: missing {field} {rel}")
        for rel in tool.get("related", []):
            if not (repo_root / rel).exists():
                errors.append(f"{tid}: missing related path {rel}")

    for missing in find_uncatalogued_scripts(repo_root, catalog):
        errors.append(f"uncatalogued script: {missing}")
    return errors


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _render_tool_card(tool: Dict[str, Any], topic_name: str) -> str:
    tid = _esc(tool["id"])
    name = _esc(tool["name"])
    path = _esc(tool["path"])
    kind = _esc(tool.get("kind", "CLI"))
    status = _esc(tool.get("status", "active"))
    safety = _esc(tool.get("safety", "read-only"))
    when = _esc(tool.get("when", ""))
    platforms = tool.get("platforms", [])
    commands = tool.get("commands", [])
    requires = tool.get("requires", [])
    related = tool.get("related", [])
    doc = tool.get("doc")

    search_blob = " ".join([
        tool["name"], tool["path"], topic_name, tool.get("when", ""),
        tool.get("kind", ""), tool.get("status", ""), tool.get("safety", ""),
        " ".join(platforms), " ".join(commands), " ".join(requires),
        " ".join(related),
    ]).lower()

    status_badge = ""
    if status == "retired":
        status_badge = '<span class="badge badge-retired">Retired</span>'
    elif status == "demo":
        status_badge = '<span class="badge badge-demo">Demo</span>'

    safety_cls = "badge-readonly" if safety == "read-only" else "badge-mutating"
    safety_label = "Read-Only" if safety == "read-only" else "Changes State"
    platform_html = "".join(
        f'<span class="badge badge-platform">{_esc(p)}</span>' for p in platforms
    )
    doc_link = (
        f'<a class="doc-link" href="{_esc(doc)}" title="Open documentation">Docs</a>'
        if doc else ""
    )

    cmd_blocks = []
    for cmd in commands:
        cmd_esc = _esc(cmd)
        cmd_blocks.append(
            '<div class="cmd-row">'
            f'<code>{cmd_esc}</code>'
            f'<button class="copy-btn" type="button" data-cmd="{cmd_esc}" '
            'title="Copy command">Copy</button>'
            '</div>'
        )
    cmds_html = "".join(cmd_blocks)

    req_html = ""
    if requires:
        items = "".join(f'<span class="meta-pill">{_esc(r)}</span>' for r in requires)
        req_html = f'<div class="meta-line"><span class="meta-label">Needs:</span> {items}</div>'

    rel_html = ""
    if related:
        items = "".join(
            f'<a class="meta-link" href="{_esc(r)}">{_esc(r)}</a>' for r in related
        )
        rel_html = f'<div class="meta-line"><span class="meta-label">Related:</span> {items}</div>'

    return f"""
      <article class="card" id="tool-{tid}"
               data-topic="{_esc(tool['topic'])}"
               data-status="{status}"
               data-safety="{safety}"
               data-kind="{kind.lower()}"
               data-search="{_esc(search_blob)}">
        <div class="card-head">
          <div>
            <h3>{name}</h3>
            <div class="path-row">
              <a class="path-chip" href="{path}">{path}</a>
              {doc_link}
            </div>
          </div>
          <div class="badges">
            <span class="badge badge-kind">{kind}</span>
            <span class="badge {safety_cls}">{safety_label}</span>
            {status_badge}
            {platform_html}
          </div>
        </div>
        <p class="when">{when}</p>
        <div class="cmds">{cmds_html}</div>
        {req_html}
        {rel_html}
      </article>"""


def render_html(catalog: Dict[str, Any]) -> str:
    """Renders the self-contained interactive HTML tool directory."""
    meta = catalog.get("meta", {})
    command = meta.get("rebuild", "./scripts/build_tool_directory.py")
    rebuild = _esc(f"{command} && {command} --check")
    title = _esc(meta.get("title", "Infrastructure Tool Directory"))
    subtitle = _esc(meta.get("subtitle", ""))
    topics = sorted(catalog.get("topic", []), key=lambda t: t.get("order", 99))
    tools = catalog.get("tool", [])
    misc = catalog.get("misc", [])

    by_topic: Dict[str, List[Dict[str, Any]]] = {t["id"]: [] for t in topics}
    for tool in tools:
        by_topic.setdefault(tool["topic"], []).append(tool)

    topic_pills = ['<button class="pill active" type="button" data-filter-topic="all">All Topics '
                   f'<span class="count">{len(tools)}</span></button>']
    topic_sections = []
    table_rows = []

    for topic in topics:
        tid = topic["id"]
        tname = topic["name"]
        ttools = by_topic.get(tid, [])
        topic_pills.append(
            f'<button class="pill" type="button" data-filter-topic="{_esc(tid)}">'
            f'{_esc(tname)} <span class="count">{len(ttools)}</span></button>'
        )
        cards = "\n".join(_render_tool_card(tool, tname) for tool in ttools)
        topic_sections.append(f"""
    <section class="topic-section" data-topic-section="{_esc(tid)}" id="topic-{_esc(tid)}">
      <div class="topic-header">
        <div>
          <h2>{_esc(tname)} <span class="topic-count">({len(ttools)})</span></h2>
          <p class="topic-summary">{_esc(topic.get('summary', ''))}</p>
        </div>
      </div>
      <div class="card-grid">
        {cards}
      </div>
    </section>""")

        for tool in ttools:
            first_cmd = (tool.get("commands") or [""])[0]
            safety = tool.get("safety", "read-only")
            status = tool.get("status", "active")
            kind = tool.get("kind", "CLI")
            search_blob = " ".join([
                tool["name"], tool["path"], tname, tool.get("when", ""),
                kind, status, safety, " ".join(tool.get("platforms", [])),
                " ".join(tool.get("commands", [])),
            ]).lower()
            table_rows.append(f"""
          <tr data-topic="{_esc(tid)}" data-status="{_esc(status)}"
              data-safety="{_esc(safety)}" data-kind="{_esc(kind.lower())}"
              data-search="{_esc(search_blob)}">
            <td><strong>{_esc(tool['name'])}</strong><br><a class="path-chip" href="{_esc(tool['path'])}">{_esc(tool['path'])}</a></td>
            <td>{_esc(tname)}</td>
            <td>{_esc(kind)}</td>
            <td>{_esc(', '.join(tool.get('platforms', [])))}</td>
            <td>{_esc(tool.get('when', ''))}</td>
            <td><code>{_esc(first_cmd)}</code></td>
          </tr>""")

    misc_rows = "".join(
        f'<tr><td><code>{_esc(m["path"])}</code></td><td>{_esc(m["role"])}</td></tr>'
        for m in misc
    )

    active_count = sum(1 for t in tools if t.get("status", "active") == "active")
    topic_count = len(topics)

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{
      --bg: #f6f8fa;
      --surface: #ffffff;
      --surface-alt: #f0f3f7;
      --border: #d8dee6;
      --text: #1b2430;
      --muted: #586575;
      --accent: #0b63ce;
      --accent-soft: #e8f1fc;
      --green: #166534;
      --green-bg: #dcfce7;
      --amber: #9a3412;
      --amber-bg: #ffedd5;
      --gray: #475569;
      --gray-bg: #e2e8f0;
      --purple: #6b21a8;
      --purple-bg: #f3e8ff;
      --code-bg: #0f172a;
      --code-fg: #e2e8f0;
      --shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0d1117;
        --surface: #161b22;
        --surface-alt: #1f2630;
        --border: #30363d;
        --text: #e6edf3;
        --muted: #8b949e;
        --accent: #58a6ff;
        --accent-soft: #172b45;
        --green: #7ee787;
        --green-bg: #122d1b;
        --amber: #f0a850;
        --amber-bg: #31200c;
        --gray: #b1bac4;
        --gray-bg: #262c36;
        --purple: #d2a8ff;
        --purple-bg: #271a3c;
        --code-bg: #090d13;
        --code-fg: #e6edf3;
        --shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    .wrap {{
      max-width: 1280px;
      margin: 0 auto;
      padding: 24px 20px 60px;
    }}
    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-end;
      gap: 16px;
      margin-bottom: 18px;
    }}
    h1 {{ margin: 0; font-size: 1.75rem; letter-spacing: -0.02em; }}
    .subtitle {{ margin: 4px 0 0; color: var(--muted); font-size: 0.96rem; }}
    .stats {{
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
    }}
    .stat-box {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 14px;
      font-size: 0.85rem;
      color: var(--muted);
      box-shadow: var(--shadow);
    }}
    .stat-box strong {{ color: var(--text); font-size: 1rem; margin-right: 4px; }}
    .controls {{
      position: sticky;
      top: 0;
      z-index: 20;
      background: var(--bg);
      padding: 12px 0 14px;
      border-bottom: 1px solid var(--border);
      margin-bottom: 20px;
    }}
    .search-row {{
      display: flex;
      gap: 10px;
      flex-wrap: wrap;
      align-items: center;
      margin-bottom: 10px;
    }}
    .search-input {{
      flex: 1 1 300px;
      padding: 10px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 0.95rem;
    }}
    .search-input:focus {{
      outline: 2px solid var(--accent);
      border-color: transparent;
    }}
    .view-toggle {{
      display: inline-flex;
      border: 1px solid var(--border);
      border-radius: 8px;
      overflow: hidden;
      background: var(--surface);
    }}
    .view-toggle button {{
      border: 0;
      background: transparent;
      color: var(--muted);
      padding: 8px 14px;
      cursor: pointer;
      font-size: 0.85rem;
      font-weight: 600;
    }}
    .view-toggle button.active {{
      background: var(--accent);
      color: #fff;
    }}
    .pill-row {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
      align-items: center;
      margin-top: 6px;
    }}
    .pill {{
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      border-radius: 999px;
      padding: 5px 12px;
      font-size: 0.82rem;
      cursor: pointer;
      transition: background 0.12s, border-color 0.12s;
    }}
    .pill:hover {{ border-color: var(--accent); }}
    .pill.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}
    .pill .count {{ opacity: 0.78; font-size: 0.78rem; margin-left: 3px; }}
    .sep {{ width: 1px; height: 20px; background: var(--border); margin: 0 4px; }}
    .topic-section {{ margin-bottom: 34px; }}
    .topic-header {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 12px;
    }}
    .topic-header h2 {{ margin: 0; font-size: 1.25rem; }}
    .topic-count {{ color: var(--muted); font-weight: 400; font-size: 0.95rem; }}
    .topic-summary {{ margin: 3px 0 0; color: var(--muted); font-size: 0.9rem; }}
    .card-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(420px, 1fr));
      gap: 14px;
    }}
    @media (max-width: 520px) {{
      .card-grid {{ grid-template-columns: 1fr; }}
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 15px 16px;
      box-shadow: var(--shadow);
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .card-head {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
    }}
    .card h3 {{ margin: 0; font-size: 1.03rem; }}
    .path-row {{
      display: flex;
      align-items: center;
      gap: 8px;
      margin-top: 3px;
      flex-wrap: wrap;
    }}
    .path-chip {{
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.78rem;
      color: var(--accent);
      text-decoration: none;
    }}
    .path-chip:hover {{ text-decoration: underline; }}
    .doc-link {{
      font-size: 0.74rem;
      padding: 1px 7px;
      border-radius: 4px;
      border: 1px solid var(--border);
      color: var(--muted);
      text-decoration: none;
    }}
    .doc-link:hover {{ border-color: var(--accent); color: var(--accent); }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 4px;
      justify-content: flex-end;
    }}
    .badge {{
      font-size: 0.72rem;
      font-weight: 600;
      padding: 2px 8px;
      border-radius: 999px;
      white-space: nowrap;
    }}
    .badge-kind {{ background: var(--accent-soft); color: var(--accent); }}
    .badge-readonly {{ background: var(--green-bg); color: var(--green); }}
    .badge-mutating {{ background: var(--amber-bg); color: var(--amber); }}
    .badge-retired {{ background: var(--gray-bg); color: var(--gray); }}
    .badge-demo {{ background: var(--purple-bg); color: var(--purple); }}
    .badge-platform {{ background: var(--surface-alt); color: var(--muted); border: 1px solid var(--border); }}
    .when {{ margin: 0; font-size: 0.9rem; color: var(--text); }}
    .cmds {{ display: flex; flex-direction: column; gap: 5px; }}
    .cmd-row {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      background: var(--code-bg);
      color: var(--code-fg);
      border-radius: 6px;
      padding: 6px 10px;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.8rem;
      overflow-x: auto;
    }}
    .cmd-row code {{ white-space: pre; }}
    .copy-btn {{
      flex: 0 0 auto;
      border: 1px solid rgba(255,255,255,0.2);
      background: rgba(255,255,255,0.08);
      color: var(--code-fg);
      border-radius: 4px;
      padding: 2px 8px;
      font-size: 0.72rem;
      cursor: pointer;
    }}
    .copy-btn:hover {{ background: rgba(255,255,255,0.18); }}
    .meta-line {{
      font-size: 0.8rem;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      gap: 5px;
      align-items: center;
    }}
    .meta-label {{ font-weight: 600; color: var(--text); }}
    .meta-pill {{
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 1px 6px;
      font-size: 0.75rem;
    }}
    .meta-link {{
      color: var(--muted);
      text-decoration: none;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 0.75rem;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 4px;
      padding: 1px 6px;
    }}
    .meta-link:hover {{ color: var(--accent); border-color: var(--accent); }}
    .table-wrap {{
      display: none;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      overflow-x: auto;
      box-shadow: var(--shadow);
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.86rem; }}
    th, td {{ text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ background: var(--surface-alt); font-weight: 600; }}
    td code {{
      background: var(--surface-alt);
      padding: 2px 6px;
      border-radius: 4px;
      font-size: 0.78rem;
    }}
    .misc-box {{
      margin-top: 36px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
    }}
    .misc-box h2 {{ margin: 0 0 10px; font-size: 1.05rem; }}
    .page-footer {{
      margin-top: 20px;
      font-size: 0.82rem;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .page-footer code {{
      background: var(--surface);
      border: 1px solid var(--border);
      padding: 2px 7px;
      border-radius: 5px;
      font-size: 0.78rem;
      color: var(--text);
    }}
    .page-footer .copy-btn {{
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
    }}
    .empty-state {{
      display: none;
      text-align: center;
      padding: 40px 20px;
      color: var(--muted);
      background: var(--surface);
      border: 1px dashed var(--border);
      border-radius: 10px;
    }}
    .hidden {{ display: none !important; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>{title}</h1>
        <p class="subtitle">{subtitle}</p>
      </div>
      <div class="stats">
        <div class="stat-box"><strong>{len(tools)}</strong> total tools</div>
        <div class="stat-box"><strong>{active_count}</strong> active</div>
        <div class="stat-box"><strong>{topic_count}</strong> topics</div>
      </div>
    </header>

    <div class="controls">
      <div class="search-row">
        <input id="search" class="search-input" type="search"
               placeholder="Filter by tool, topic, command, host, or platform (press / to focus)..."
               aria-label="Filter tools">
        <div class="view-toggle" role="group" aria-label="View mode">
          <button type="button" class="active" data-view="cards">Grouped Cards</button>
          <button type="button" data-view="table">Compact Table</button>
        </div>
      </div>
      <div class="pill-row">
        {"".join(topic_pills)}
      </div>
      <div class="pill-row">
        <button class="pill active" type="button" data-filter-attr="all">All Modes</button>
        <button class="pill" type="button" data-filter-attr="safety:read-only">Read-Only</button>
        <button class="pill" type="button" data-filter-attr="safety:mutating">Changes State</button>
        <span class="sep"></span>
        <button class="pill" type="button" data-filter-attr="status:active">Active Only</button>
        <button class="pill" type="button" data-filter-attr="status:retired">Retired</button>
        <button class="pill" type="button" data-filter-attr="kind:tui">TUI</button>
        <button class="pill" type="button" data-filter-attr="kind:service">Services</button>
      </div>
    </div>

    <main id="cards-view">
      {"".join(topic_sections)}
    </main>

    <div id="table-view" class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Tool</th>
            <th>Topic</th>
            <th>Kind</th>
            <th>Platforms</th>
            <th>When to use</th>
            <th>Example</th>
          </tr>
        </thead>
        <tbody>
          {"".join(table_rows)}
        </tbody>
      </table>
    </div>

    <div id="empty-state" class="empty-state">
      No tools match the current filter. Clear the search or switch back to <strong>All Topics</strong>.
    </div>

    <section class="misc-box">
      <h2>Other Directories &amp; Legacy Files</h2>
      <table>
        <thead><tr><th>Path</th><th>Role</th></tr></thead>
        <tbody>{misc_rows}</tbody>
      </table>
    </section>

    <footer class="page-footer">
      <span>Generated from <a class="path-chip" href="tools_catalog.toml">tools_catalog.toml</a>.</span>
      <span>Rebuild / check:</span>
      <code>{rebuild}</code>
      <button class="copy-btn" type="button" data-cmd="{rebuild}" title="Copy rebuild command">Copy</button>
    </footer>
  </div>

  <script>
    (function () {{
      const searchEl = document.getElementById("search");
      const cardsView = document.getElementById("cards-view");
      const tableView = document.getElementById("table-view");
      const emptyEl = document.getElementById("empty-state");
      let activeTopic = "all";
      let activeAttr = "all";
      let viewMode = "cards";

      function matches(el, q) {{
        if (activeTopic !== "all" && el.dataset.topic !== activeTopic) return false;
        if (activeAttr !== "all") {{
          const [key, val] = activeAttr.split(":");
          const actual = el.dataset[key] || "";
          if (key === "kind") {{
            if (!actual.includes(val)) return false;
          }} else if (actual !== val) {{
            return false;
          }}
        }}
        if (q && !(el.dataset.search || "").includes(q)) return false;
        return true;
      }}

      function applyFilters() {{
        const q = searchEl.value.trim().toLowerCase();
        let visible = 0;

        document.querySelectorAll(".card").forEach((card) => {{
          const show = matches(card, q);
          card.classList.toggle("hidden", !show);
          if (show) visible++;
        }});

        document.querySelectorAll(".topic-section").forEach((sec) => {{
          const anyShown = sec.querySelector(".card:not(.hidden)") !== null;
          sec.classList.toggle("hidden", !anyShown);
        }});

        document.querySelectorAll("#table-view tbody tr").forEach((row) => {{
          row.classList.toggle("hidden", !matches(row, q));
        }});

        emptyEl.style.display = visible === 0 ? "block" : "none";
      }}

      document.querySelectorAll("[data-filter-topic]").forEach((btn) => {{
        btn.addEventListener("click", () => {{
          document.querySelectorAll("[data-filter-topic]").forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          activeTopic = btn.dataset.filterTopic;
          applyFilters();
        }});
      }});

      document.querySelectorAll("[data-filter-attr]").forEach((btn) => {{
        btn.addEventListener("click", () => {{
          document.querySelectorAll("[data-filter-attr]").forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          activeAttr = btn.dataset.filterAttr;
          applyFilters();
        }});
      }});

      document.querySelectorAll("[data-view]").forEach((btn) => {{
        btn.addEventListener("click", () => {{
          document.querySelectorAll("[data-view]").forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          viewMode = btn.dataset.view;
          cardsView.style.display = viewMode === "cards" ? "block" : "none";
          tableView.style.display = viewMode === "table" ? "block" : "none";
        }});
      }});

      document.querySelectorAll(".copy-btn").forEach((btn) => {{
        btn.addEventListener("click", async () => {{
          const text = btn.dataset.cmd || "";
          try {{
            await navigator.clipboard.writeText(text);
            btn.textContent = "Copied";
            setTimeout(() => {{ btn.textContent = "Copy"; }}, 1200);
          }} catch (_err) {{
            btn.textContent = "Failed";
            setTimeout(() => {{ btn.textContent = "Copy"; }}, 1200);
          }}
        }});
      }});

      searchEl.addEventListener("input", applyFilters);
      document.addEventListener("keydown", (e) => {{
        if (e.key === "/" && document.activeElement !== searchEl) {{
          e.preventDefault();
          searchEl.focus();
        }} else if (e.key === "Escape" && document.activeElement === searchEl) {{
          searchEl.value = "";
          applyFilters();
          searchEl.blur();
        }}
      }});
    }})();
  </script>
</body>
</html>
"""


def main(argv: Optional[List[str]] = None) -> int:
    """Validates the catalog and builds or checks `tools.html`."""
    args = build_parser().parse_args(argv)
    args.catalog = args.catalog or args.root / DEFAULT_CATALOG.name
    args.output = args.output or args.root / DEFAULT_OUTPUT.name
    if not args.catalog.is_file():
        print(f"error: catalog not found: {args.catalog}", file=sys.stderr)
        return 1

    try:
        catalog = load_catalog(args.catalog)
    except (OSError, tomllib.TOMLDecodeError) as error:
        print(f"error: {args.catalog}: {error}", file=sys.stderr)
        return 1

    errors = validate_catalog(args.catalog.resolve().parent, catalog)
    if errors:
        for item in errors:
            print(f"error: {item}", file=sys.stderr)
        return 1

    rendered = render_html(catalog)
    if args.check:
        if not args.output.is_file():
            print(f"error: {args.output} does not exist; run build_tool_directory.py",
                  file=sys.stderr)
            return 1
        if args.output.read_text(encoding="utf-8") != rendered:
            print(f"error: {args.output} is out of date; run build_tool_directory.py",
                  file=sys.stderr)
            return 1
        print(f"OK: {args.output} is up to date ({len(catalog.get('tool', []))} tools).")
        return 0

    if args.dry_run:
        print(f"Would write {len(rendered)} bytes ({len(catalog.get('tool', []))} tools) "
              f"to {args.output}.")
        return 0

    args.output.write_text(rendered, encoding="utf-8")
    print(f"Wrote {args.output} ({len(catalog.get('tool', []))} tools across "
          f"{len(catalog.get('topic', []))} topics).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
