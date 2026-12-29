"""Lightweight, XSS-safe Markdown-to-HTML renderer for JD and Fit Report modals."""

from __future__ import annotations

import html
import re

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_FENCE_RE = re.compile(r"^\s*```(.*)$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)\d+\.\s+(.*)$")
_BQ_RE = re.compile(r"^\s*&gt;\s?(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")

_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<!['\"=])(https?://[^\s<]+)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)|(?<!_)_([^_\n]+?)_(?!_)")


def _is_safe_http_url(raw_url: str) -> bool:
    unescaped = html.unescape(raw_url).strip().lower()
    return unescaped.startswith("http://") or unescaped.startswith("https://")


def _format_inline(escaped_text: str) -> str:
    """Format inline Markdown on already html.escape()-d text without introducing XSS."""
    placeholders: dict[str, str] = {}

    def _stash(fragment: str) -> str:
        token = f"\x00MDTOK{len(placeholders)}\x00"
        placeholders[token] = fragment
        return token

    # 1. Stash inline code first so formatting chars inside code aren't touched
    def _repl_code(m: re.Match[str]) -> str:
        return _stash(f"<code>{m.group(1)}</code>")

    text = _CODE_SPAN_RE.sub(_repl_code, escaped_text)

    # 2. Stash explicit Markdown links [label](url)
    def _repl_md_link(m: re.Match[str]) -> str:
        label = m.group(1)
        href = m.group(2)
        if not _is_safe_http_url(href):
            return label
        return _stash(f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>')

    text = _MD_LINK_RE.sub(_repl_md_link, text)

    # 3. Stash bare http(s) URLs (trimming trailing punctuation)
    def _repl_bare_url(m: re.Match[str]) -> str:
        raw = m.group(1)
        trailing = ""
        while raw and raw[-1] in (".", ",", ";", ":", ")", "]", "!"):
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        if not raw or not _is_safe_http_url(raw):
            return m.group(0)
        return _stash(f'<a href="{raw}" target="_blank" rel="noopener noreferrer">{raw}</a>') + trailing

    text = _BARE_URL_RE.sub(_repl_bare_url, text)

    # 4. Bold and italic
    text = _BOLD_RE.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", text)
    text = _ITALIC_RE.sub(lambda m: f"<em>{m.group(1) or m.group(2)}</em>", text)

    # 5. Restore stashed inline code / links (allow nested bold/italic inside link labels if needed)
    for token, fragment in placeholders.items():
        text = text.replace(token, fragment)
    return text


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_table_alignments(sep_line: str, expected_cols: int) -> list[str] | None:
    if "|" not in sep_line:
        return None
    cells = _split_table_row(sep_line)
    if len(cells) != expected_cols or not cells:
        return None
    aligns: list[str] = []
    for cell in cells:
        c = cell.replace(" ", "")
        if not _TABLE_SEP_CELL_RE.match(c):
            return None
        if c.startswith(":") and c.endswith(":"):
            aligns.append("center")
        elif c.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def render_markdown_html(md_text: str) -> str:
    """Convert Markdown text into clean, XSS-safe HTML."""
    if not md_text or not md_text.strip():
        return '<p class="md-empty">(Empty document)</p>'

    # Escape HTML comments? Keep normal text escaped; strip HTML comment placeholders gently
    cleaned = re.sub(r"<!--.*?-->", "", md_text, flags=re.DOTALL)
    escaped_lines = html.escape(cleaned, quote=True).replace("\r\n", "\n").split("\n")

    out: list[str] = []
    i = 0
    n = len(escaped_lines)

    while i < n:
        line = escaped_lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            code_lines: list[str] = []
            i += 1
            while i < n and not _FENCE_RE.match(escaped_lines[i]):
                code_lines.append(escaped_lines[i])
                i += 1
            if i < n:
                i += 1
            out.append(f"<pre><code>{chr(10).join(code_lines)}</code></pre>")
            continue

        # Horizontal rule
        if _HR_RE.match(line):
            out.append("<hr />")
            i += 1
            continue

        # Heading
        h_match = _HEADING_RE.match(line)
        if h_match:
            level = len(h_match.group(1))
            out.append(f"<h{level}>{_format_inline(h_match.group(2).strip())}</h{level}>")
            i += 1
            continue

        # GFM Table
        if "|" in line and i + 1 < n:
            headers = _split_table_row(line)
            aligns = _parse_table_alignments(escaped_lines[i + 1], len(headers))
            if aligns is not None:
                th_html = "".join(
                    f'<th style="text-align:{aligns[idx]}">{_format_inline(h)}</th>'
                    for idx, h in enumerate(headers)
                )
                rows_html: list[str] = []
                i += 2
                while i < n and "|" in escaped_lines[i] and escaped_lines[i].strip():
                    row_cells = _split_table_row(escaped_lines[i])
                    padded = (row_cells + [""] * len(headers))[: len(headers)]
                    tds = "".join(
                        f'<td style="text-align:{aligns[idx]}">{_format_inline(val)}</td>'
                        for idx, val in enumerate(padded)
                    )
                    rows_html.append(f"<tr>{tds}</tr>")
                    i += 1
                out.append(
                    '<div class="md-table-wrap"><table><thead><tr>'
                    + th_html
                    + "</tr></thead><tbody>"
                    + "".join(rows_html)
                    + "</tbody></table></div>"
                )
                continue

        # Blockquote
        bq_match = _BQ_RE.match(line)
        if bq_match:
            bq_lines: list[str] = []
            while i < n:
                m = _BQ_RE.match(escaped_lines[i])
                if not m:
                    break
                bq_lines.append(_format_inline(m.group(1)))
                i += 1
            out.append(f"<blockquote>{'<br />'.join(bq_lines)}</blockquote>")
            continue

        # Unordered list (with optional 1-level nested sub-bullets)
        ul_match = _UL_RE.match(line)
        if ul_match:
            list_html: list[str] = ["<ul>"]
            base_indent = len(ul_match.group(1))
            while i < n:
                m = _UL_RE.match(escaped_lines[i])
                if not m:
                    break
                indent = len(m.group(1))
                content = _format_inline(m.group(2).strip())
                if indent > base_indent:
                    # Nest inside a sub-list
                    sub_items: list[str] = [f"<li>{content}</li>"]
                    i += 1
                    while i < n:
                        sm = _UL_RE.match(escaped_lines[i])
                        if not sm or len(sm.group(1)) <= base_indent:
                            break
                        sub_items.append(f"<li>{_format_inline(sm.group(2).strip())}</li>")
                        i += 1
                    if len(list_html) > 1 and list_html[-1].endswith("</li>"):
                        list_html[-1] = list_html[-1][:-5] + "<ul>" + "".join(sub_items) + "</ul></li>"
                    else:
                        list_html.append("<li><ul>" + "".join(sub_items) + "</ul></li>")
                else:
                    list_html.append(f"<li>{content}</li>")
                    i += 1
            list_html.append("</ul>")
            out.append("".join(list_html))
            continue

        # Ordered list (with optional nested unordered bullets)
        ol_match = _OL_RE.match(line)
        if ol_match:
            list_html = ["<ol>"]
            while i < n:
                m = _OL_RE.match(escaped_lines[i])
                if m:
                    list_html.append(f"<li>{_format_inline(m.group(2).strip())}</li>")
                    i += 1
                    continue
                sub_ul = _UL_RE.match(escaped_lines[i])
                if sub_ul and len(sub_ul.group(1)) >= 2 and len(list_html) > 1 and list_html[-1].endswith("</li>"):
                    sub_items = []
                    while i < n:
                        sm = _UL_RE.match(escaped_lines[i])
                        if not sm or len(sm.group(1)) < 2:
                            break
                        sub_items.append(f"<li>{_format_inline(sm.group(2).strip())}</li>")
                        i += 1
                    list_html[-1] = list_html[-1][:-5] + "<ul>" + "".join(sub_items) + "</ul></li>"
                    continue
                break
            list_html.append("</ol>")
            out.append("".join(list_html))
            continue

        # Paragraph (collect consecutive plain lines)
        para_lines: list[str] = []
        while i < n:
            cur = escaped_lines[i]
            cur_s = cur.strip()
            if (
                not cur_s
                or _HEADING_RE.match(cur)
                or _HR_RE.match(cur)
                or _FENCE_RE.match(cur)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
                or _BQ_RE.match(cur)
                or ("|" in cur and i + 1 < n and _parse_table_alignments(escaped_lines[i + 1], len(_split_table_row(cur))) is not None)
            ):
                break
            para_lines.append(_format_inline(cur_s))
            i += 1
        out.append(f"<p>{' '.join(para_lines)}</p>")

    return "\n".join(out)
