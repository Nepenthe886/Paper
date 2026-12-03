#!/usr/bin/env python3
"""Minimal Markdown -> HTML renderer for project docs (no external deps)."""
import re, sys, html


def inline(text: str) -> str:
    # protect inline code spans first
    codes = []
    def stash(m):
        codes.append(m.group(1))
        return f"\x00{len(codes)-1}\x00"
    text = re.sub(r"`([^`]+)`", stash, text)
    text = html.escape(text, quote=False)
    # bold
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    # links [x](y)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', text)
    # restore code
    def unstash(m):
        return "<code>" + html.escape(codes[int(m.group(1))], quote=False) + "</code>"
    text = re.sub(r"\x00(\d+)\x00", unstash, text)
    return text


def convert(md: str) -> str:
    lines = md.splitlines()
    out = []
    i = 0
    n = len(lines)
    in_list = False
    list_type = None

    def close_list():
        nonlocal in_list, list_type
        if in_list:
            out.append(f"</{list_type}>")
            in_list = False
            list_type = None

    while i < n:
        line = lines[i]
        s = line.strip()

        # fenced code block
        if s.startswith("```"):
            close_list()
            lang = s[3:].strip() or "text"
            j = i + 1
            code = []
            while j < n and not lines[j].strip().startswith("```"):
                code.append(lines[j])
                j += 1
            out.append(f'<pre class="code"><code class="lang-{html.escape(lang)}">' +
                       html.escape("\n".join(code), quote=False) + "</code></pre>")
            i = j + 1
            continue

        # blank
        if not s:
            close_list()
            i += 1
            continue

        # horizontal rule
        if re.fullmatch(r"-{3,}", s):
            close_list()
            out.append("<hr/>")
            i += 1
            continue

        # heading
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            close_list()
            level = len(m.group(1))
            out.append(f"<h{level}>{inline(m.group(2).strip())}</h{level}>")
            i += 1
            continue

        # table: header line + separator
        if s.startswith("|") and i + 1 < n and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            close_list()
            header = [c.strip() for c in s.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < n and lines[j].strip().startswith("|"):
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                j += 1
            out.append("<table><thead><tr>" +
                       "".join(f"<th>{inline(c)}</th>" for c in header) + "</tr></thead><tbody>")
            for r in rows:
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>")
            out.append("</tbody></table>")
            i = j
            continue

        # blockquote
        if s.startswith(">"):
            close_list()
            buf = []
            j = i
            while j < n and lines[j].strip().startswith(">"):
                buf.append(lines[j].strip().lstrip(">").strip())
                j += 1
            out.append("<blockquote>" + "<br/>".join(inline(b) for b in buf if b) + "</blockquote>")
            i = j
            continue

        # list
        lm = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if lm:
            indent = len(lm.group(1))
            kind = "ul" if lm.group(2) in ("-", "*") else "ol"
            if not in_list or list_type != kind:
                close_list()
                out.append(f"<{kind}>")
                in_list, list_type = True, kind
            out.append("<li>" + inline(lm.group(3).strip()) + "</li>")
            i += 1
            continue
        if in_list and indent > 0 and s:
            # continuation of list item
            out[-1] = out[-1][:-5] + " " + inline(s) + "</li>"
            i += 1
            continue

        # paragraph
        close_list()
        buf = [s]
        j = i + 1
        while j < n:
            t = lines[j].strip()
            if (not t or t.startswith("```") or t.startswith("#") or t.startswith("|")
                    or t.startswith(">") or re.match(r"^(\s*)([-*]|\d+\.)\s+", lines[j])
                    or re.fullmatch(r"-{3,}", t)):
                break
            buf.append(t)
            j += 1
        out.append("<p>" + inline(" ".join(buf)) + "</p>")
        i = j

    close_list()
    return "\n".join(out)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    body = convert(open(src, encoding="utf-8").read())
    html_doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>任务流程文档</title>
<style>
@page {{ size: A4; margin: 18mm 16mm 18mm 16mm; }}
body {{ font-family: "Noto Sans CJK SC", "Noto Sans CJK JP", "Segoe UI", sans-serif;
       font-size: 10.5pt; line-height: 1.6; color: #1c2330; }}
h1 {{ font-size: 20pt; color: #14345a; border-bottom: 2px solid #14345a; padding-bottom: 6px; }}
h2 {{ font-size: 15pt; color: #1e3a5f; margin-top: 22px; border-left: 5px solid #24507a; padding-left: 9px; }}
h3 {{ font-size: 12.5pt; color: #24507a; margin-top: 16px; }}
h4 {{ font-size: 11pt; color: #333; }}
p {{ margin: 6px 0; }}
table {{ border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 9pt; page-break-inside: auto; }}
th, td {{ border: 1px solid #c9ced8; padding: 4px 6px; vertical-align: top; }}
th {{ background: #eef2f8; }}
tr {{ page-break-inside: avoid; }}
pre.code {{ background: #0f172a; color: #dbe4f0; padding: 9px 11px; border-radius: 6px;
            font-size: 8.5pt; white-space: pre-wrap; word-break: break-word; }}
code {{ background: #eef1f5; padding: 1px 4px; border-radius: 3px; font-size: 9pt; }}
pre code {{ background: transparent; padding: 0; color: inherit; }}
blockquote {{ margin: 10px 0; padding: 8px 12px; border-left: 4px solid #98a8c0;
              background: #f4f7fb; color: #33415a; }}
ul, ol {{ margin: 5px 0 5px 20px; padding-left: 0; }}
li {{ margin: 2px 0; }}
hr {{ border: 0; border-top: 1px solid #d5dae3; margin: 14px 0; }}
a {{ color: #1f5fa8; text-decoration: none; }}
</style></head><body>
{body}
</body></html>"""
    open(dst, "w", encoding="utf-8").write(html_doc)
    print("wrote", dst, len(html_doc), "bytes")


if __name__ == "__main__":
    main()
