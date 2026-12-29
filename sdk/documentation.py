"""Read only curated, release-local documentation. No site, network or checkout access."""
from functools import lru_cache
from pathlib import Path
import re

from sdk.contract import compact, digest, fields, require

ROOT = Path(__file__).resolve().parents[1]
# The caller selects a logical ID, never a filesystem path.
DOCUMENTS = {
    "delivery": ("构建、制品与 Release，部署、下载和 Registry 推荐回退", "docs/delivery.md"),
    "hosts": ("主机接入、能力装配与扩容", "docs/spec/reference/hosts.md"),
    "deployment": ("详细规则、同仓多应用与推断", "docs/application-deployment.md"),
    "guide": ("开发速查、本地和仓库来源、发布验证", "docs/agent-guide.md"),
    "store": ("应用商店、软件源、工具包与套件安装", "docs/spec/reference/app-center.md"),
    "nodes": ("运行节点和构建机能力、适配与验收", "docs/spec/reference/store-nodes.md"),
    "sharing": ("仅核对 Loom 组合的共享契约角色时查", "catalog/loom.yaml"),
    "probe": ("单应用示例 · Dockerfile、端口与健康检查", "deploy/probe-server/deployment.yaml"),
    "devops": ("服务示例 · Compose、PostgreSQL 专库与输入", "deploy/devops/deployment.yaml"),
}
MAX_PAGE = 5000
# Leave space for the transport envelope and pagination in an 8 KiB receipt.
PAGE_BYTES = 7000


@lru_cache(maxsize=1)
def _library():
    library = {}
    for key, (title, filename) in DOCUMENTS.items():
        path = ROOT / filename
        try:
            require(path.resolve(strict=True) == path and path.is_file()
                    and path.stat().st_size <= 256 * 1024, "docs_unavailable", doc=key)
            body = path.read_text(encoding="utf-8-sig")
        except (OSError, RuntimeError, UnicodeError):
            require(False, "docs_unavailable", doc=key)
        library[key] = (dict(doc=key, title=title, file=filename, length=len(body)), body)
    return library, digest(library)[:20]


def _number(args, key, default, low, high):
    value = args.get(key, default)
    require(type(value) is int and low <= value <= high, "invalid_input", field=key)
    return value


def _sections(body, title):
    """Keep headings inside Markdown examples out of the navigation index."""
    start, pos, fence = 0, 0, None
    for line in body.splitlines(keepends=True):
        if fence:
            if line.strip().startswith(fence):
                fence = None
        elif line.startswith(("~~~", "```")):
            fence = line[:3]
        elif re.match(r"^#{1,6} ", line):
            if pos > start:
                yield start, pos, title
            start, title = pos, line.lstrip("# ").strip()
        pos += len(line)
    yield start, len(body), title


def _index(library, version):
    items = []
    for info, body in library.values():
        entry = dict(info)
        if len(body) > 2000:
            entry["sections"] = [name for _, _, name in _sections(body, info["title"])]
        items.append(entry)
    # Use the published first subsection, not a second copy of the template.
    info, body = library["guide"]
    headings = iter(_sections(body, info["title"]))
    next(headings)  # document title
    start, end, _ = next(headings)
    return dict(mode="index", version=version, guide=body[start:end].strip(), items=items,
                hint="已附 guide 首节。仅在具体规则不明确时用 doc 和 section 读对应节，或用 query 查术语。"
                     "槽名、路径和端口以项目及运行位置为准。线上状态和访问地址查 inspect。")


def _snippet(info, body, section, hit, before, after):
    pos = hit.start()
    lo, hi = max(pos - before, 0), min(hit.end() + after, len(body))
    return dict(doc=info["doc"], file=info["file"], section=section,
                line=body.count("\n", 0, pos) + 1, offset=pos,
                start=lo, end=hi, text=body[lo:hi])


def _chapters(library, doc):
    for key, (info, body) in library.items():
        if doc and key != doc:
            continue
        for start, end, section in _sections(body, info["title"]):
            yield info, body, start, end, section


def _search(library, doc, patterns, before, after):
    for info, body, start, end, section in _chapters(library, doc):
        if all(pattern.search(body, start, end) for pattern in patterns[1:]):
            for hit in patterns[0].finditer(body, start, end):
                yield _snippet(info, body, section, hit, before, after)


def _related(library, doc, patterns, before, after, limit):
    """On a miss, rank sections by distinct terms, then prefer the requested anchor."""
    candidates = []
    for info, body, start, end, section in _chapters(library, doc):
        hits = [pattern.search(body, start, end) for pattern in patterns]
        if not any(hits):
            continue
        first = next(hit for hit in hits if hit)
        matched = [hit.group() for hit in hits if hit]
        rank = (len(matched), bool(hits[0]), start - first.start())
        snippet = _snippet(info, body, section, first, before, after)
        candidates.append((rank, dict(snippet, matched=matched)))
    best = sorted(candidates, key=lambda pair: pair[0], reverse=True)[:min(2, limit)]
    suggestions = [item for _, item in best]
    return suggestions if len(compact(suggestions).encode()) <= PAGE_BYTES else suggestions[:1]


def _position(args, version):
    scope = [version, {k: v for k, v in args.items() if k != "cursor"}]

    def cursor(index):
        return str(index) + "." + digest([scope, index])[:24]

    if "cursor" not in args:
        return 0, cursor
    raw = args["cursor"]
    require(isinstance(raw, str) and re.fullmatch(r"[0-9]{1,7}\.[0-9a-f]{24}", raw), "stale_cursor")
    index = int(raw.partition(".")[0])
    require(raw == cursor(index), "stale_cursor")
    return index, cursor


def _read(args, library, version):
    fields(args, "doc", "section cursor" if "section" in args else "offset length cursor")
    info, body = library[args["doc"]]
    skip, cursor = _position(args, version)
    stop = len(body)
    result = dict(info, mode="read", version=version)
    if "section" in args:
        sections = {name: (a, b) for a, b, name in _sections(body, info["title"])}
        name = args["section"]
        require(isinstance(name, str) and name in sections, "unknown_section", available=list(sections))
        base, stop = sections[name]
        result["section"] = name
        size = 4000
    else:
        base = _number(args, "offset", 0, 0, stop)
        size = _number(args, "length", 2000, 1, 4000)
    start = base + skip
    require(start <= stop, "stale_cursor")
    result.update(start=start, line=body.count("\n", 0, start) + 1)
    # Fit the escaped UTF-8 JSON, not just the number of code points.
    text = body[start:min(start + size, stop)]
    budget = PAGE_BYTES - len(compact(result).encode()) - 120  # end, cursor and next_offset
    if len(compact(text).encode()) > budget:
        lo, hi = 0, len(text)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if len(compact(text[:mid]).encode()) <= budget:
                lo = mid
            else:
                hi = mid
        text = text[:lo]
    end = start + len(text)
    result.update(text=text, end=end)
    if end < stop:
        result["cursor"] = cursor(end - base)
        if "section" not in args:
            result["next_offset"] = end
    return result


def lookup(args):
    fields(args, "", "query doc section before after limit offset length cursor")
    library, version = _library()
    doc = args.get("doc")
    if "doc" in args:
        require(isinstance(doc, str) and doc in library, "unknown_document", available=list(library))
    if not args:
        return _index(library, version)
    if "query" not in args:
        return _read(args, library, version)

    fields(args, "query", "doc before after limit cursor")
    query = args["query"]
    require(isinstance(query, str) and 0 < len(query) <= 100 and query.strip(),
            "invalid_input", field="query")
    before = _number(args, "before", 100, 0, 1000)
    after = _number(args, "after", 220, 0, 1000)
    limit = _number(args, "limit", 4, 1, 10)
    skip, cursor = _position(args, version)
    items = []
    result = dict(mode="search", version=version, items=items)
    budget = MAX_PAGE
    terms = {term.lower(): term for term in query.split()}
    patterns = [re.compile(re.escape(term), re.IGNORECASE) for term in terms.values()]
    remaining = PAGE_BYTES
    for n, hit in enumerate(_search(library, doc, patterns, before, after)):
        if n < skip:
            continue
        cost = len(compact(hit).encode())
        if len(items) >= limit or len(hit["text"]) > budget or (items and cost > remaining):
            result["cursor"] = cursor(n)
            break
        items.append(hit)
        budget -= len(hit["text"])
        remaining -= cost
    if not items:
        result["hint"] = "没有命中。请缩短关键词，或不传参数查看目录。"
        if len(patterns) > 1 and not skip:
            related = _related(library, doc, patterns, before, after, limit)
            if related:
                result.update(related=related, hint="没有同节全匹配。related 仅为部分匹配，matched 列出该节实际出现的词。"
                              "项目具体值查项目说明，部署现状查 inspect。")
    return result
