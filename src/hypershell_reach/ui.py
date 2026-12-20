from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html import escape
from typing import Any, get_args
from urllib.parse import urlencode
from pathlib import Path, PurePosixPath
import json

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from .config import ReachConfig, load_config
from .read_model import ReachReadModel
from .peer_sync import imported_items, peer_status
from .runs import RunStatus, RunOperation, RunExecutionMode, RunExecutionClass
from .tasks import TaskStatus
from .candidates import CandidateState
from .ui_assets import CSS, REACH_MARK_SVG, JAVASCRIPT
from .skill_pages import render_skill_document, read_skill_image, skill_url, file_url, asset_url, download_url
from .skills import _resolve_file, list_skill_files
from .ui_docs import USER_GUIDE, DocumentationPage, TocItem, documentation_groups, render_document, technical_page

_NAV = (
    ("Overview", "/"),
    ("Targets", "/targets"),
    ("Tooling", "/tooling"),
    ("Runs", "/runs"),
    ("Tasks", "/tasks"),
    ("Peers", "/peers"),
    ("Skills", "/skills"),
)

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}

_ASSET_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}

_SUCCESS_STATES = {"succeeded", "success", "completed", "enabled", "ready"}
_WARNING_STATES = {"running", "partial", "blocked", "waiting", "unknown", "observed"}
_ERROR_STATES = {"failed", "error", "remote_error", "transport_error", "timeout", "local_error", "interrupted"}


@dataclass(frozen=True)
class _Link:
    href: str
    label: str


def _brand() -> str:
    return """
<a class="brand" href="/" aria-label="Open Hypershell Reach overview">
  <img class="brand-mark" src="/assets/reach-mark.svg" alt="" width="44" height="44">
  <span class="brand-copy"><strong>Hypershell</strong><small>Hypershell Reach</small></span>
</a>
"""


def _nav_links(active: str | None) -> str:
    items: list[str] = []
    for label, href in _NAV:
        current = ' aria-current="page"' if href == active else ""
        items.append(f'<a href="{href}"{current}>{escape(label)}</a>')
    return "".join(items)


_CONTEXT_HELP = {
    "/": "/help",
    "/targets": "/help/technical/configuration",
    "/tooling": "/help/technical/tools",
    "/runs": "/help/technical/runs-and-tasks",
    "/tasks": "/help/technical/runs-and-tasks",
    "/skills": "/help/technical/skills",
}


def _context_help(active: str | None) -> str:
    href = _CONTEXT_HELP.get(active or "")
    if not href:
        return ""
    return (
        f'<a class="icon-button contextual-help" href="{href}" aria-label="About this page" '
        'data-tooltip="About this page"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9"/><path d="M9.7 9a2.6 2.6 0 1 1 4.45 1.84c-.9.86-2.15 1.27-2.15 2.66"/>'
        '<path d="M12 17h.01"/></svg></a>'
    )


def _page(title: str, intro: str, content: str, *, active: str | None = None, diagrams: bool = False) -> HTMLResponse:
    diagram_scripts = (
        '<script src="/assets/mermaid-12.0.0.min.js" defer></script>'
        '<script src="/assets/dompurify-3.4.16.min.js" defer></script>'
        '<script src="/assets/skill-mermaid.js" defer></script>'
    ) if diagrams else ""
    document = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <meta name="color-scheme" content="dark">
  <meta name="theme-color" content="#050816">
  <title>{escape(title)} · Hypershell Reach</title>
  <link rel="icon" href="/assets/reach-mark.svg" type="image/svg+xml">
  <link rel="stylesheet" href="/assets/app.css">
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="site-header" aria-label="Product header">
    <div class="header-leading">
      <button id="mobile-menu-toggle" class="icon-button mobile-menu-toggle" type="button" aria-label="Open navigation" aria-haspopup="dialog" aria-controls="mobile-navigation" aria-expanded="false">
        <svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
      </button>
      {_brand()}
    </div>
    <nav class="primary-navigation" aria-label="Primary navigation">{_nav_links(active)}</nav>
    <div class="header-actions">
      <a class="icon-button utility-help" href="/help" aria-label="Help" data-tooltip="Help"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.7 9a2.6 2.6 0 1 1 4.45 1.84c-.9.86-2.15 1.27-2.15 2.66"/><path d="M12 17h.01"/></svg></a>
      <span class="availability-badge" aria-label="Runtime availability: Available">Runtime available</span>
      <span class="mode-badge" aria-label="Mode: Read-only">Read-only</span>
    </div>
    <span class="navigation-progress" aria-hidden="true"></span>
  </header>
  <main id="main-content" tabindex="-1">
    <div class="page-heading-row"><div><h1>{escape(title)}</h1><p class="page-summary">{escape(intro)}</p></div>{_context_help(active)}</div>
    {content}
  </main>
  <dialog id="mobile-navigation" class="mobile-navigation-sheet" aria-labelledby="mobile-navigation-title">
    <div class="mobile-sheet-layout">
      <div class="mobile-sheet-heading">
        <div>{_brand()}</div>
        <button id="close-mobile-navigation" class="icon-button" type="button" aria-label="Close navigation"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg></button>
      </div>
      <span id="mobile-navigation-title" class="sr-only">Hypershell Reach navigation</span>
      <nav class="mobile-primary-navigation" aria-label="Mobile primary navigation">{_nav_links(active)}</nav>
      <div class="mobile-utility-navigation">
        <a class="mobile-utility-link" href="/help"><svg class="ui-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.7 9a2.6 2.6 0 1 1 4.45 1.84c-.9.86-2.15 1.27-2.15 2.66"/><path d="M12 17h.01"/></svg><span>Help</span></a>
        <span class="availability-badge" aria-label="Runtime availability: Available">Runtime available</span>
        <span class="mode-badge" aria-label="Mode: Read-only">Read-only</span>
      </div>
    </div>
  </dialog>
  <script src="/assets/app.js" defer></script>
  {diagram_scripts}
</body>
</html>"""
    headers = dict(_SECURITY_HEADERS)
    if diagrams:
        # Mermaid 12 generates inline SVG presentation attributes/styles.
        # Scope the CSS exception to Skill detail pages; scripts remain self-only.
        headers["Content-Security-Policy"] = headers["Content-Security-Policy"].replace(
            "style-src 'self'", "style-src 'self' 'unsafe-inline'"
        )
    return HTMLResponse(document, headers=headers)


def _status_class(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in _SUCCESS_STATES:
        return "success"
    if normalized in _WARNING_STATES:
        return "warning"
    if normalized in _ERROR_STATES:
        return "error"
    return "neutral"


def _value(key: str, value: Any) -> str:
    if isinstance(value, _Link):
        return f'<a href="{escape(value.href)}">{escape(value.label)}</a>'
    if value is None or value == "":
        return '<span class="muted">—</span>'
    if isinstance(value, bool):
        label = "Yes" if value else "No"
        return f'<span class="status-badge neutral">{label}</span>'
    if isinstance(value, (list, tuple, set)):
        if not value:
            return '<span class="muted">—</span>'
        return "".join(f'<span class="tag">{escape(str(item))}</span>' for item in value)
    if key == "status":
        text = str(value)
        return f'<span class="status-badge {_status_class(text)}">{escape(text)}</span>'
    return escape(str(value))


def _table_query(request: Request, updates: dict[str, str | int | None]) -> str:
    params = dict(request.query_params)
    for key, value in updates.items():
        if value is None or value == "":
            params.pop(key, None)
        else:
            params[key] = str(value)
    query = urlencode(params)
    return f"{request.url.path}?{query}" if query else request.url.path


def _search_value(value: Any) -> str:
    if isinstance(value, _Link):
        return value.label
    if isinstance(value, (list, tuple, set)):
        return " ".join(str(item) for item in value)
    return "" if value is None else str(value)


def _table(
    columns: Sequence[tuple[str, str]],
    rows: Sequence[dict[str, Any]],
    *,
    request: Request | None = None,
    prefix: str = "",
    search_fields: Sequence[str] = (),
    sort_fields: Sequence[str] = (),
    filter_field: str | None = None,
    filter_label: str = "Filter",
    default_sort: str | None = None,
    default_desc: bool = False,
    page_size=25,
    server_total: int | None = None,
    filter_options: Sequence[str] | None = None,
) -> str:
    source_rows = list(rows)
    if request is None or not (search_fields or sort_fields or filter_field):
        if not source_rows:
            return '<div class="data-region"><div class="empty">No entries.</div></div>'
        head = "".join(f'<th scope="col">{escape(label)}</th>' for _, label in columns)
        body = "".join(
            "<tr>" + "".join(
                f'<td data-label="{escape(label)}">{_value(key, row.get(key))}</td>' for key, label in columns
            ) + "</tr>"
            for row in source_rows
        )
        return f'<div class="data-region"><div class="table-wrap" tabindex="0"><table class="data-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div></div>'

    name = lambda key: f"{prefix}_{key}" if prefix else key
    query = request.query_params.get(name("q"), "").strip()
    selected_filter = request.query_params.get(name("filter"), "").strip()
    requested_sort = request.query_params.get(name("sort"), default_sort or "").strip()
    sort_key = requested_sort if requested_sort in sort_fields else (default_sort if default_sort in sort_fields else "")
    direction = request.query_params.get(name("dir"), "desc" if default_desc else "asc").lower()
    descending = direction == "desc"
    try:
        page = max(1, int(request.query_params.get(name("page"), "1")))
    except ValueError:
        page = 1

    filtered = source_rows
    if query and server_total is None:
        needle = query.casefold()
        filtered = [
            row for row in filtered
            if any(needle in _search_value(row.get(field)).casefold() for field in search_fields)
        ]
    if filter_field and selected_filter and server_total is None:
        filtered = [row for row in filtered if _search_value(row.get(filter_field)) == selected_filter]
    if sort_key and server_total is None:
        filtered.sort(
            key=lambda row: (_search_value(row.get(sort_key)).casefold(), _search_value(row.get("id")).casefold()),
            reverse=descending,
        )

    total = len(filtered) if server_total is None else server_total
    max_page = max(1, (total + page_size - 1) // page_size)
    page = min(page, max_page)
    start = (page - 1) * page_size
    visible = filtered[start:start + page_size] if server_total is None else filtered

    controls: list[str] = ['<form class="table-controls" method="get">']
    if search_fields:
        controls.append(
            f'<label class="table-search"><span>Search</span><input type="search" name="{escape(name("q"))}" '
            f'value="{escape(query)}" placeholder="Search visible fields"></label>'
        )
    if filter_field:
        options = list(filter_options) if filter_options is not None else sorted({_search_value(row.get(filter_field)) for row in source_rows if _search_value(row.get(filter_field))})
        option_html = ['<option value="">All</option>']
        for value in options:
            selected = ' selected' if value == selected_filter else ''
            option_html.append(f'<option value="{escape(value)}"{selected}>{escape(value)}</option>')
        controls.append(
            f'<label class="table-filter"><span>{escape(filter_label)}</span><select name="{escape(name("filter"))}">'
            f'{"".join(option_html)}</select></label>'
        )
    if sort_key:
        controls.append(f'<input type="hidden" name="{escape(name("sort"))}" value="{escape(sort_key)}">')
        controls.append(f'<input type="hidden" name="{escape(name("dir"))}" value="{escape(direction)}">')
    controls.append('<button class="secondary-action" type="submit">Apply</button>')
    controls.append(f'<a class="button-link" href="{escape(request.url.path)}">Clear</a>')
    controls.append('</form>')

    head_cells: list[str] = []
    for key, label in columns:
        if key not in sort_fields:
            head_cells.append(f'<th scope="col">{escape(label)}</th>')
            continue
        active = key == sort_key
        next_direction = "asc" if active and descending else "desc" if active else "asc"
        aria_sort = ("descending" if descending else "ascending") if active else "none"
        arrow = "↓" if active and descending else "↑" if active else "↕"
        href = _table_query(
            request,
            {name("sort"): key, name("dir"): next_direction, name("page"): None},
        )
        head_cells.append(
            f'<th scope="col" aria-sort="{aria_sort}"><a class="sort-link" href="{escape(href)}">'
            f'{escape(label)} <span aria-hidden="true">{arrow}</span></a></th>'
        )

    if visible:
        body = "".join(
            "<tr>" + "".join(
                f'<td data-label="{escape(label)}">{_value(key, row.get(key))}</td>' for key, label in columns
            ) + "</tr>"
            for row in visible
        )
        table = (
            f'<div class="table-wrap" tabindex="0"><table class="data-table"><thead><tr>{"".join(head_cells)}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>'
        )
    else:
        empty = "No entries match the current filters." if query or selected_filter else "No entries."
        table = f'<div class="empty">{empty}</div>'

    context = f'{total} result' if total == 1 else f'{total} results'
    if total:
        context += f' · showing {start + 1}–{min(start + page_size, total)}'
    pagination = ""
    if max_page > 1:
        links = []
        if page > 1:
            links.append(f'<a class="button-link" href="{escape(_table_query(request, {name("page"): page - 1}))}">Previous</a>')
        links.append(f'<span>Page {page} of {max_page}</span>')
        if page < max_page:
            links.append(f'<a class="button-link" href="{escape(_table_query(request, {name("page"): page + 1}))}">Next</a>')
        pagination = f'<nav class="table-pagination" aria-label="Results pages">{"".join(links)}</nav>'

    return (
        f'{"".join(controls)}<div class="data-region"><p class="result-context" role="status">{escape(context)}</p>'
        f'{table}{pagination}</div>'
    )


def _query_options(request: Request, kind: str, *, html: bool = False, prefix: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a bounded server query; only approved names reach SQL builders."""
    params = request.query_params
    name = lambda key: f"{prefix}_{key}" if prefix else key
    default_limit = 25 if html else (500 if kind == "tasks" else 100)
    limit = int(params.get(name("limit"), str(default_limit)))
    offset = int(params.get(name("offset"), "0"))
    if html:
        limit = 25
        offset = (max(1, int(params.get(name("page"), "1"))) - 1) * limit
    if not 1 <= limit <= 500 or not 0 <= offset <= 10_000_000:
        raise ValueError("invalid pagination")
    allowed_sorts = {
        "runs": ("id", "started_at", "ended_at", "status", "target", "operation", "execution_mode", "execution_class"),
        "tasks": ("id", "title", "status", "updated_at", "created_at", "archived_at", "project_ref"),
        "candidates": ("id", "title", "status", "updated_at", "created_at", "recurrence_count"),
    }
    default_sort = "started_at" if kind == "runs" else "updated_at"
    sort = params.get(name("sort"), default_sort)
    direction = params.get(name("dir"), "desc")
    if sort not in allowed_sorts[kind] or direction not in ("asc", "desc"):
        raise ValueError("invalid sort")
    filters: dict[str, Any] = {}
    status = params.get(name("filter") if html else "status")
    if status:
        valid = get_args({"runs": RunStatus, "tasks": TaskStatus, "candidates": CandidateState}[kind])
        if status not in valid:
            raise ValueError("invalid status")
        filters["state" if kind == "candidates" else "status"] = status
    strings = {"runs": ("task_id", "target", "operation", "execution_mode", "execution_class", "started_after", "started_before", "ended_after", "ended_before"), "tasks": ("project_ref",), "candidates": ("owner_id",)}[kind]
    for key in (*strings, "q"):
        value = params.get(name(key))
        if value:
            if len(value) > 512 or not value.isprintable():
                raise ValueError("invalid filter")
            filters[key] = value
    if kind == "runs":
        for key, contract in (("operation", RunOperation), ("execution_mode", RunExecutionMode), ("execution_class", RunExecutionClass)):
            if key in filters and filters[key] not in get_args(contract):
                raise ValueError("invalid execution filter")
    booleans = {"runs": ("retained", "ambiguous"), "tasks": ("retained", "blocked", "archived"), "candidates": ()}[kind]
    for key in booleans:
        value = params.get(name(key))
        if value is not None:
            if key == "archived" and value == "all":
                filters[key] = None
            elif value in ("true", "false"):
                filters[key] = value == "true"
            else:
                raise ValueError("invalid boolean filter")
    return filters, {"limit": limit, "offset": offset, "sort": sort, "descending": direction == "desc"}


def _safe_table(
    loader: Callable[[], list[dict[str, Any]]],
    columns: Sequence[tuple[str, str]],
    **table_options: Any,
) -> str:
    try:
        rows = loader()
    except (OSError, RuntimeError, ValueError):
        return '<div class="notice error" role="alert">This view is temporarily unavailable.</div>'
    return _table(columns, rows, **table_options)


def _count_label(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def _overview_card(
    title: str,
    href: str,
    metric: str,
    description: str,
    *,
    detail: str | None = None,
    state: str = "neutral",
) -> str:
    detail_html = f'<span class="overview-detail">{escape(detail)}</span>' if detail else ""
    return (
        f'<a class="destination-card state-{escape(state)}" href="{href}">'
        f'<h2>{escape(title)}</h2>'
        f'<strong class="overview-metric">{escape(metric)}</strong>'
        f'<p>{escape(description)}</p>'
        f'{detail_html}<span class="card-link">Open {escape(title.lower())} →</span></a>'
    )


def _panel(title: str, description: str, content: str, *, element_id: str | None = None) -> str:
    identifier = f' id="{escape(element_id)}"' if element_id else ""
    return (
        f'<section class="panel panel-accent"{identifier}>'
        f'<div class="section-heading"><div><h2>{escape(title)}</h2><p>{escape(description)}</p></div></div>'
        f"{content}</section>"
    )


def _details(items: Sequence[tuple[str, str, Any]]) -> str:
    body = "".join(
        f'<div class="detail-item"><dt>{escape(label)}</dt><dd>{_value(key, value)}</dd></div>'
        for key, label, value in items
    )
    return f'<dl class="detail-grid">{body}</dl>'


def _text_list(items: Sequence[Any], *, empty: str = "None recorded.") -> str:
    if not items:
        return f'<p class="muted">{escape(empty)}</p>'
    return '<ul class="detail-list">' + "".join(f'<li>{escape(str(item))}</li>' for item in items) + '</ul>'


def _mapping_table(rows: Sequence[dict[str, Any]], columns: Sequence[tuple[str, str]]) -> str:
    return _table(columns, rows)


def _error_page(title: str, message: str, *, status_code: int = 404) -> Response:
    return PlainTextResponse(message, status_code=status_code, headers={"Cache-Control": "no-store"})


def _docs_navigation(active_page: DocumentationPage) -> str:
    guide_current = ' aria-current="page"' if active_page.slug == USER_GUIDE.slug else ""
    parts = [
        '<p class="docs-nav-title">Guide</p>',
        '<div class="docs-nav-links">',
        f'<a href="/help"{guide_current}>User guide</a>',
        "</div>",
        '<p class="docs-nav-title">Technical reference</p>',
    ]
    for group, pages in documentation_groups():
        parts.append(f'<p class="docs-nav-group">{escape(group)}</p><div class="docs-nav-links">')
        for page in pages:
            current = ' aria-current="page"' if page.slug == active_page.slug else ""
            parts.append(f'<a href="{page.route}"{current}>{escape(page.title)}</a>')
        parts.append("</div>")
    navigation = f'<nav aria-label="Help sections">{"".join(parts)}</nav>'
    return (
        f'<aside class="docs-navigation docs-navigation-desktop">{navigation}</aside>'
        '<details class="docs-navigation docs-navigation-mobile">'
        '<summary>Help menu</summary>'
        f'{navigation}</details>'
    )


def _docs_toc(items: Sequence[TocItem]) -> str:
    if not items:
        body = '<p class="empty-toc">No sections on this page.</p>'
    else:
        links = "".join(
            f'<a class="level-{item.level}" href="#{escape(item.anchor)}">{escape(item.title)}</a>' for item in items
        )
        body = f'<nav aria-label="On this page">{links}</nav>'
    return f'<aside class="docs-toc"><h2>On this page</h2>{body}</aside>'


def _documentation_layout(page: DocumentationPage) -> str:
    rendered = render_document(page)
    return (
        '<div class="docs-layout">'
        f"{_docs_navigation(page)}"
        f'<article class="docs-article">{rendered.html}</article>'
        f"{_docs_toc(rendered.toc)}"
        "</div>"
    )


def create_app(config: ReachConfig) -> Starlette:
    model = ReachReadModel(config)

    def home(_: Request) -> Response:
        try:
            target_rows = model.targets()
            enabled_targets = sum(1 for row in target_rows if row.get("enabled"))
            targets_card = _overview_card(
                "Targets",
                "/targets",
                f"{enabled_targets}/{len(target_rows)} enabled",
                "Systems Hypershell Reach can connect to and what they support.",
            )
        except (OSError, RuntimeError, ValueError):
            targets_card = _overview_card(
                "Targets", "/targets", "Unavailable", "Target information could not be read.", state="error"
            )

        try:
            tool_rows = model.tooling()
            tool_metric = _count_label(len(tool_rows), "managed tool")
        except (OSError, RuntimeError, ValueError):
            tool_rows = []
            tool_metric = "Unavailable"
        try:
            candidates_configured, candidate_rows = model.candidates()
            candidate_detail = (
                _count_label(len(candidate_rows), "tooling candidate")
                if candidates_configured
                else "No candidate registry configured"
            )
        except (OSError, RuntimeError, ValueError):
            candidate_detail = "Tooling candidates unavailable"
        tooling_card = _overview_card(
            "Tooling",
            "/tooling",
            tool_metric,
            "Reusable tools and gaps being considered for automation.",
            detail=candidate_detail,
            state="error" if tool_metric == "Unavailable" else "neutral",
        )

        try:
            run_rows = model.recent_run_summaries()
            failed_runs = sum(1 for row in run_rows if _status_class(str(row.get("status") or "")) == "error")
            running_runs = sum(1 for row in run_rows if str(row.get("status") or "").lower() == "running")
            run_detail_parts = []
            if running_runs:
                run_detail_parts.append(_count_label(running_runs, "running"))
            if failed_runs:
                run_detail_parts.append(_count_label(failed_runs, "failed run"))
            runs_card = _overview_card(
                "Runs",
                "/runs",
                _count_label(len(run_rows), "recent run"),
                "Recent Hypershell Reach activity and outcomes.",
                detail=" · ".join(run_detail_parts) or "No failures in the visible history",
                state="warning" if running_runs or failed_runs else "neutral",
            )
        except (OSError, RuntimeError, ValueError):
            runs_card = _overview_card(
                "Runs", "/runs", "Unavailable", "Recent run information could not be read.", state="error"
            )

        try:
            active_tasks = sum(model.task_count(status=status) for status in ("active", "partial", "blocked"))
            held_tasks = model.task_count(status="on-hold")
            completed_tasks = model.task_count(status="completed")
            tasks_card = _overview_card(
                "Tasks",
                "/tasks",
                _count_label(active_tasks, "active task"),
                "Continuity records for work that may span sessions.",
                detail=f'{_count_label(held_tasks, "on-hold task")} · {_count_label(completed_tasks, "completed task")}',
            )
        except (OSError, RuntimeError, ValueError):
            tasks_card = _overview_card(
                "Tasks", "/tasks", "Unavailable", "Task information could not be read.", state="error"
            )

        try:
            skill_reports = model.skill_source_summaries()
            unavailable_sources = [report for report in skill_reports if not report.get("available", False)]
            if unavailable_sources:
                skills_card = _overview_card(
                    "Skills",
                    "/skills",
                    "Unavailable",
                    "One or more configured skill sources cannot be read.",
                    detail=_count_label(len(unavailable_sources), "unavailable source"),
                    state="error",
                )
            else:
                skill_count = sum(int(report.get("count") or 0) for report in skill_reports)
                skills_card = _overview_card(
                    "Skills",
                    "/skills",
                    _count_label(skill_count, "skill"),
                    "Shared Agent Skills Hypershell Reach can read.",
                    detail=_count_label(len(skill_reports), "configured source"),
                )
        except (OSError, RuntimeError, ValueError):
            skills_card = _overview_card(
                "Skills", "/skills", "Unavailable", "Skill information could not be read.", state="error"
            )

        help_card = _overview_card(
            "Help",
            "/help",
            "User guide + technical reference",
            "How to use, configure and maintain Hypershell Reach.",
        )
        cards = "".join((targets_card, tooling_card, runs_card, tasks_card, skills_card, help_card))
        return _page(
            "Overview",
            "See what Hypershell Reach can access, what ran recently and where to find details.",
            f'<div class="overview-grid">{cards}</div>',
            active="/",
        )

    def targets(_: Request) -> Response:
        content = _safe_table(
            model.targets,
            (
                ("id", "ID"),
                ("display_name", "Name"),
                ("transport", "Transport"),
                ("capabilities", "Capabilities"),
                ("enabled", "Enabled"),
                ("max_timeout_seconds", "Max timeout (s)"),
                ("max_output_bytes", "Max output (bytes)"),
            ),
        )
        return _page(
            "Targets",
            "Systems Hypershell Reach can connect to and what they support. Connection details and credentials stay hidden.",
            _panel("Configured targets", "Configured systems available to Hypershell Reach.", content),
            active="/targets",
        )

    def _candidates_content(request: Request) -> str:
        try:
            total = None
            if model.candidate_store is not None:
                filters, paging = _query_options(request, "candidates", html=True, prefix="candidates")
                total = model.candidate_count(**filters)
                paging["offset"] = min(paging["offset"], max(0, (total - 1) // 25) * 25)
                configured, rows = model.candidates(**filters, **paging)
            else:
                configured, rows = model.candidates()
        except (OSError, RuntimeError, ValueError):
            return '<div class="notice error" role="alert">Tooling candidates are temporarily unavailable.</div>'
        notice = "" if configured else '<div class="notice">No tooling registry is configured.</div>'
        linked_rows: list[dict[str, Any]] = []
        for row in rows:
            linked = dict(row)
            if row.get("structured"):
                candidate_id = str(row["id"])
                linked["title"] = _Link(f"/candidates/{candidate_id}", str(row["title"]))
                linked["id"] = _Link(f"/candidates/{candidate_id}", candidate_id)
            linked_rows.append(linked)
        return notice + _table(
            (
                ("title", "Title"),
                ("status", "Status"),
                ("recurrence_count", "Occurrences"),
                ("promotion_reason", "Promotion reason"),
                ("id", "ID"),
            ),
            linked_rows,
            request=request,
            prefix="candidates",
            search_fields=("title", "status", "promotion_reason", "id"),
            sort_fields=("title", "status", "id", "updated_at", "recurrence_count"),
            filter_field="status",
            filter_label="Status",
            default_sort="updated_at",
            default_desc=True,
            server_total=total,
            filter_options=get_args(CandidateState) if total is not None else None,
        )

    def tooling(request: Request) -> Response:
        def managed_rows() -> list[dict[str, Any]]:
            rows = model.tooling()
            for row in rows:
                tool_id = str(row["id"])
                row["id"] = _Link(f"/tooling/{tool_id}", tool_id)
            return rows

        managed = _safe_table(
            managed_rows,
            (
                ("name", "Name"),
                ("domain", "Domain"),
                ("description", "Description"),
                ("source", "Source"),
                ("interpreter", "Interpreter"),
                ("requires", "Requires"),
                ("mutating", "Mutating"),
                ("idempotent", "Idempotent"),
                ("id", "ID"),
            ),
            request=request,
            prefix="tools",
            search_fields=("name", "domain", "description", "source", "interpreter", "requires", "id"),
            sort_fields=("name", "domain", "source", "interpreter", "mutating"),
            filter_field="domain",
            filter_label="Domain",
            default_sort="name",
        )
        content = '<div class="section-stack">' + _panel(
            "Managed tools",
            "Reviewed tools Hypershell Reach can run. Source code and deployment paths stay hidden.",
            managed,
        ) + _panel(
            "Tooling candidates",
            "Recurring gaps that may justify reusable automation.",
            _candidates_content(request),
            element_id="candidates",
        ) + "</div>"
        return _page("Tooling", "See reusable tools and gaps being considered for automation.", content, active="/tooling")

    def runs(request: Request) -> Response:
        try:
            filters, paging = _query_options(request, "runs", html=True)
            total = model.run_count(**filters)
            paging["offset"] = min(paging["offset"], max(0, (total - 1) // 25) * 25)
        except ValueError:
            return _error_page("Invalid query", "Invalid query parameters.", status_code=400)
        def run_rows() -> list[dict[str, Any]]:
            rows = model.run_summaries(**filters, **paging)
            for row in rows:
                run_id = str(row["id"])
                row["id"] = _Link(f"/runs/{run_id}", run_id)
                if row.get("task_id"):
                    task_id = str(row["task_id"])
                    row["task_id"] = _Link(f"/tasks/{task_id}", task_id)
            return rows

        content = _safe_table(
            run_rows,
            (
                ("id", "Run"),
                ("status", "Status"),
                ("operation", "Operation"),
                ("target", "Target"),
                ("started_at", "Started"),
                ("ended_at", "Ended"),
                ("task_id", "Task"),
                ("script_id", "Script"),
                ("ambiguous", "Ambiguous"),
                ("retained", "Retained"),
            ),
            request=request,
            search_fields=("id", "status", "operation", "target", "task_id", "script_id"),
            sort_fields=("started_at", "status", "operation", "target", "ended_at"),
            filter_field="status",
            filter_label="Status",
            default_sort="started_at",
            default_desc=True,
            server_total=total,
            filter_options=get_args(RunStatus),
        )
        return _page(
            "Runs",
            "Recent Hypershell Reach activity. Command text, arguments and output are not stored here.",
            _panel("Recent activity", "The latest Hypershell Reach run records.", content),
            active="/runs",
        )

    def tasks(request: Request) -> Response:
        try:
            filters, paging = _query_options(request, "tasks", html=True)
            total = model.task_count(**filters)
            paging["offset"] = min(paging["offset"], max(0, (total - 1) // 25) * 25)
        except ValueError:
            return _error_page("Invalid query", "Invalid query parameters.", status_code=400)
        def task_rows() -> list[dict[str, Any]]:
            rows = model.task_summaries(**filters, **paging)
            for row in rows:
                task_id = str(row["id"])
                row["id"] = _Link(f"/tasks/{task_id}", task_id)
            return rows

        content = _safe_table(
            task_rows,
            (
                ("id", "Task"),
                ("title", "Title"),
                ("status", "Status"),
                ("updated_at", "Updated"),
                ("retained", "Retained"),
            ),
            request=request,
            search_fields=("id", "title", "status"),
            sort_fields=("id", "title", "status", "updated_at"),
            filter_field="status",
            filter_label="Status",
            default_sort="updated_at",
            default_desc=True,
            server_total=total,
            filter_options=get_args(TaskStatus),
        )
        return _page(
            "Tasks",
            "Work continuity records that may span sessions. Detailed private context stays hidden.",
            _panel("Task records", "Current Hypershell Reach task summaries.", content),
            active="/tasks",
        )

    def tool_detail(request: Request) -> Response:
        tool_id = request.path_params["tool_id"]
        try:
            record = model.tool(tool_id)
        except ValueError:
            return _error_page("Tool not found", "Tool not found.")
        except (OSError, RuntimeError):
            return _error_page("Tool unavailable", "Tool detail is temporarily unavailable.", status_code=503)
        arguments = list(record.get("arguments") or [])
        argument_rows = [
            {
                "name": item.get("name"),
                "type": item.get("type"),
                "required": item.get("required"),
                "description": item.get("description"),
            }
            for item in arguments
        ]
        content = '<div class="section-stack">' + _panel(
            "Tool contract",
            "Stable managed-tool identity and safe execution metadata.",
            _details(
                (
                    ("id", "ID", record.get("id")),
                    ("name", "Name", record.get("name")),
                    ("description", "Description", record.get("description")),
                    ("domain", "Domain", record.get("domain")),
                    ("source", "Source", record.get("source")),
                    ("interpreter", "Interpreter", record.get("interpreter")),
                    ("requires", "Requires", record.get("requires")),
                    ("mutating", "Mutating", record.get("mutating")),
                    ("idempotent", "Idempotent", record.get("idempotent")),
                    ("timeout_seconds", "Timeout (s)", record.get("timeout_seconds")),
                    ("sha256", "SHA-256", record.get("sha256")),
                    ("bytes", "Bytes", record.get("bytes")),
                )
            ),
        ) + _panel(
            "Arguments",
            "Declared argument names and types only. Runtime values are never shown here.",
            _mapping_table(argument_rows, (("name", "Name"), ("type", "Type"), ("required", "Required"), ("description", "Description"))),
        ) + '</div>'
        return _page(str(record.get("name") or tool_id), "Managed tool detail.", content, active="/tooling")

    def run_detail(request: Request) -> Response:
        run_id = request.path_params["run_id"]
        try:
            record = model.run(run_id)
        except ValueError:
            return _error_page("Run not found", "Run not found.")
        except (OSError, RuntimeError):
            return _error_page("Run unavailable", "Run detail is temporarily unavailable.", status_code=503)

        purpose = record.get("purpose")
        purpose_content = (
            f'<p class="detail-prose">{escape(str(purpose))}</p>'
            if purpose
            else '<div class="notice">Purpose is unavailable for this historical run.</div>'
        )
        script_id = record.get("script_id")
        script_value: Any = (
            _Link(f"/tooling/{script_id}", str(script_id)) if script_id else None
        )
        task_id = record.get("task_id")
        task_value: Any = _Link(f"/tasks/{task_id}", str(task_id)) if task_id else None
        result_summary = record.get("result_summary")
        result_content = (
            f'<p class="detail-prose">{escape(str(result_summary))}</p>'
            if result_summary
            else '<div class="notice">A bounded result summary is unavailable for this historical run.</div>'
        )
        content = '<div class="section-stack">' + _panel(
            "Purpose",
            "Human-readable reason for the execution.",
            purpose_content,
        ) + _panel(
            "Execution",
            "Technical operation, target and associated continuity context.",
            _details(
                (
                    ("id", "Run", record.get("id")),
                    ("operation", "Operation", record.get("operation")),
                    ("script_id", "Managed tool", script_value),
                    ("target", "Target", record.get("target")),
                    ("status", "Status", record.get("status")),
                    ("task_id", "Task", task_value),
                    ("started_at", "Started", record.get("started_at")),
                    ("ended_at", "Ended", record.get("ended_at")),
                )
            ),
        ) + _panel(
            "Result summary",
            "Bounded server-generated outcome. Raw command, arguments and output content are not persisted.",
            result_content,
        ) + _panel(
            "Diagnostics",
            "Bounded secret-safe execution metadata only.",
            _details(
                (
                    ("timeout_seconds", "Timeout (s)", record.get("timeout_seconds")),
                    ("exit_code", "Exit code", record.get("exit_code")),
                    ("timed_out", "Timed out", record.get("timed_out")),
                    ("duration_ms", "Duration (ms)", record.get("duration_ms")),
                    ("stdout_bytes", "Stdout bytes", record.get("stdout_bytes")),
                    ("stderr_bytes", "Stderr bytes", record.get("stderr_bytes")),
                    ("stdout_truncated", "Stdout truncated", record.get("stdout_truncated")),
                    ("stderr_truncated", "Stderr truncated", record.get("stderr_truncated")),
                    ("error_type", "Error type", record.get("error_type")),
                    ("ambiguous", "Ambiguous outcome", record.get("ambiguous")),
                    ("may_mutate", "May mutate", record.get("may_mutate")),
                    ("idempotent", "Idempotent", record.get("idempotent")),
                    ("retained", "Retained", record.get("retained")),
                )
            ),
        ) + '</div>'
        return _page(run_id, "Execution detail without raw command, argument values or output content.", content, active="/runs")

    def task_detail(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            record = model.task(task_id)
            filters, paging = _query_options(request, "runs", html=True, prefix="runs")
            filters["task_id"] = task_id
            related_total = model.run_count(**filters)
            paging["offset"] = min(paging["offset"], max(0, (related_total - 1) // 25) * 25)
            related = model.run_summaries(**filters, **paging)
        except ValueError:
            return _error_page("Task not found", "Task not found.")
        except (OSError, RuntimeError):
            return _error_page("Task unavailable", "Task detail is temporarily unavailable.", status_code=503)

        continuity = record.get("continuity") or {}
        related_rows: list[dict[str, Any]] = []
        for run in related:
            row = dict(run)
            run_id = str(row["id"])
            row["id"] = _Link(f"/runs/{run_id}", run_id)
            row["purpose"] = row.get("purpose") or "Purpose unavailable for historical run."
            related_rows.append(row)

        source_rows = list(continuity.get("sources") or [])
        assumption_rows = list(continuity.get("assumptions") or [])
        content = '<div class="section-stack">' + _panel(
            "Task record",
            "Full safe continuity identity and current lifecycle state.",
            _details(
                (
                    ("id", "Task", record.get("id")),
                    ("schema_version", "Schema version", record.get("schema_version")),
                    ("revision", "Revision", record.get("revision")),
                    ("title", "Title", record.get("title")),
                    ("objective", "Objective", record.get("objective")),
                    ("project_ref", "Project reference", record.get("project_ref")),
                    ("status", "Status", record.get("status")),
                    ("next_action", "Next action", record.get("next_action")),
                    ("retained", "Retained", record.get("retained")),
                    ("created_at", "Created", record.get("created_at")),
                    ("updated_at", "Updated", record.get("updated_at")),
                    ("archived_at", "Archived", record.get("archived_at")),
                )
            ),
        ) + _panel(
            "Authorization and recovery",
            "Operator boundary and recovery information preserved with the Task.",
            _details(
                (
                    ("authorization", "Authorization", continuity.get("authorization")),
                    ("recovery", "Recovery", continuity.get("recovery")),
                )
            ),
        ) + _panel(
            "Sources",
            "Evidence references that informed the continuity record.",
            _mapping_table(source_rows, (("classification", "Classification"), ("reference", "Reference"), ("purpose", "Purpose"))),
        ) + _panel(
            "Completed",
            "Work already completed for this Task.",
            _text_list(continuity.get("completed") or []),
        ) + _panel(
            "Validation",
            "Acceptance and validation already performed.",
            _text_list(continuity.get("validation") or []),
        ) + _panel(
            "Cleanup",
            "Cleanup actions already completed.",
            _text_list(continuity.get("cleanup") or []),
        ) + _panel(
            "Blockers",
            "Current blockers preserved for continuation.",
            _text_list(continuity.get("blockers") or []),
        ) + _panel(
            "Assumptions",
            "Explicit assumptions and their impact if wrong.",
            _mapping_table(assumption_rows, (("statement", "Statement"), ("evidence_class", "Evidence"), ("impact_if_wrong", "Impact"), ("decision", "Decision"))),
        ) + _panel(
            "Related Runs",
            "Runs are derived exclusively from Run.task_id; the Task stores no backlink list.",
            _table(
                (("purpose", "Purpose"), ("status", "Status"), ("operation", "Operation"), ("target", "Target"), ("started_at", "Started"), ("id", "Run")),
                related_rows,
                request=request,
                prefix="runs",
                search_fields=("id", "purpose", "status", "target", "operation"),
                sort_fields=("started_at", "status", "target", "operation"),
                filter_field="status",
                filter_label="Status",
                default_sort="started_at",
                default_desc=True,
                server_total=related_total,
                filter_options=get_args(RunStatus),
            ),
        ) + '</div>'
        return _page(str(record.get("title") or task_id), "Task continuity detail and purpose-first related execution history.", content, active="/tasks")

    def candidate_detail(request: Request) -> Response:
        candidate_id = request.path_params["candidate_id"]
        try:
            record = model.candidate(candidate_id)
        except ValueError:
            return _error_page("Candidate not found", "Structured Candidate detail is not available.")
        except (OSError, RuntimeError):
            return _error_page("Candidate unavailable", "Candidate detail is temporarily unavailable.", status_code=503)

        problem = record["problem"]
        proposal = record["proposal"]
        safety = proposal["safety"]
        ownership = record["ownership"]
        promotion = record["promotion"]
        implementation = record.get("implementation") or {}
        task_id = implementation.get("task_id")
        task_value: Any = _Link(f"/tasks/{task_id}", str(task_id)) if task_id else None
        final_reference = implementation.get("final_reference")
        final_value: Any = None
        if final_reference:
            reference_id = str(final_reference.get("id"))
            if final_reference.get("kind") == "managed-tool":
                final_value = _Link(f"/tooling/{reference_id}", reference_id)
            else:
                final_value = reference_id

        content = '<div class="section-stack">' + _panel(
            "Problem",
            "The bounded automation opportunity this Candidate is intended to address.",
            _details(
                (
                    ("summary", "Summary", problem.get("summary")),
                    ("cause", "Cause", problem.get("cause")),
                    ("recurrence_count", "Occurrences", problem.get("recurrence_count")),
                    ("recurrence", "Legacy recurrence context", problem.get("recurrence")),
                )
            ) + '<h3>Evidence</h3>' + _text_list(problem.get("evidence") or []),
        ) + _panel(
            "Proposal",
            "The proposed reusable capability and typed interface.",
            _details(
                (
                    ("capability", "Capability", proposal.get("capability")),
                    ("proposed_tool_id", "Proposed tool ID", proposal.get("proposed_tool_id")),
                )
            ) + '<h3>Required inputs</h3>' + _mapping_table(proposal.get("required_inputs") or [], (("name", "Name"), ("description", "Description"))) + '<h3>Expected outputs</h3>' + _mapping_table(proposal.get("expected_outputs") or [], (("name", "Name"), ("description", "Description"))),
        ) + _panel(
            "Safety",
            "Declared execution and secret-access boundary.",
            _details(
                (
                    ("mutating", "Mutating", safety.get("mutating")),
                    ("secret_access", "Secret access", safety.get("secret_access")),
                    ("boundary", "Boundary", safety.get("boundary")),
                )
            ),
        ) + _panel(
            "Ownership and lifecycle",
            "Stable ownership, promotion state and implementation references.",
            _details(
                (
                    ("owner_id", "Owner", ownership.get("owner_id")),
                    ("status", "State", promotion.get("state")),
                    ("rationale", "Promotion rationale", promotion.get("rationale")),
                    ("state_reason", "State reason", promotion.get("state_reason")),
                    ("task_id", "Implementation Task", task_value),
                    ("final_reference", "Final managed capability", final_value),
                    ("revision", "Revision", record.get("revision")),
                    ("created_at", "Created", record.get("created_at")),
                    ("updated_at", "Updated", record.get("updated_at")),
                )
            ),
        ) + _panel(
            "Acceptance contract",
            "Conditions that must hold before the Candidate can be accepted as implemented or automated.",
            _text_list(proposal.get("acceptance") or []),
        ) + '</div>'
        return _page(str(record.get("title") or candidate_id), "Structured Candidate proposal, safety, ownership and acceptance contract.", content, active="/tooling")

    def skill_detail(request: Request) -> Response:
        skill_id = request.path_params["skill_id"]
        try:
            skill = model.skill(skill_id)
        except ValueError:
            return _error_page("Skill not found", "Skill not found.")
        except (OSError, RuntimeError):
            return _error_page("Skills unavailable", "Skills temporarily unavailable.", status_code=503)

        selected = request.query_params.get("file", "SKILL.md")
        manifest = tuple(str(item["path"]) for item in list_skill_files(skill))
        if selected not in manifest:
            return _error_page("File not found", "Skill file not found.")

        try:
            if PurePosixPath(selected).suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
                rendered = ('<img class="skill-preview-image" alt="' + escape(selected, quote=True)
                            + '" src="' + escape(asset_url(skill.id, selected), quote=True) + '">')
                toc = ()
            elif PurePosixPath(selected).suffix.lower() == ".md":
                document = render_skill_document(skill, selected)
                rendered = document.html
                toc = document.toc
            else:
                raw_file = _resolve_file(skill, selected)
                if raw_file.stat().st_size > 1_048_576:
                    rendered = '<div class="notice">File too large to preview. Use the read-only file link.</div>'
                else:
                    try:
                        raw = raw_file.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        rendered = '<p class="muted">Binary file: preview unavailable.</p>'
                    else:
                        rendered = '<pre><code>' + escape(raw) + '</code></pre>'
                toc = ()
        except (OSError, ValueError, UnicodeError):
            return _error_page("File unavailable", "Skill file unavailable.", status_code=404)

        title = str(skill.name)
        details = _details((
            ("id", "Qualified ID", skill.id),
            ("source", "Source", skill.source_id),
            ("source_type", "Source type", skill.source_type),
            ("provenance", "Origin", skill.provenance),
            ("effective", "Active", "Unresolved (content-only)" if skill.source_type == "hermes" else skill.effective),
            ("enabled", "Enabled", "Unresolved (content-only)" if skill.source_type == "hermes" else skill.enabled),
            ("version", "Version", skill.frontmatter.get("version", "Not declared")),
            ("category", "Category", skill.category),
            ("description", "Description", skill.description),
            ("sha256", "SKILL.md SHA-256", skill.sha256),
        ))
        other_metadata = json.dumps(skill.frontmatter, ensure_ascii=False, indent=2, default=str)
        file_links = "".join(
            '<a' + (' aria-current="page"' if path == selected else '') +
            ' href="' + escape(file_url(skill.id, path), quote=True) + '">' +
            escape(path) + '</a>'
            for path in manifest
        )
        sidebar = (
            '<aside class="docs-navigation docs-navigation-desktop">'
            '<nav aria-label="Skill files"><p class="docs-nav-title">Skill files</p>'
            '<div class="docs-nav-links">' + file_links + '</div></nav></aside>'
            '<details class="docs-navigation docs-navigation-mobile"><summary>Skill files</summary>'
            '<nav class="docs-nav-links" aria-label="Skill files">' + file_links + '</nav></details>'
        )
        original_toggle = ""
        extra_provenance = (
            '<details class="skill-frontmatter"><summary>Source provenance details</summary>'
            '<pre><code>' + escape(json.dumps(skill.provenance_details, ensure_ascii=False, indent=2, default=str))
            + '</code></pre></details>'
        ) if skill.provenance_details else ""
        if selected == "SKILL.md":
            # The raw source remains accessible, including its frontmatter.
            original = _resolve_file(skill, "SKILL.md").read_text(encoding="utf-8")
            original_toggle = (
                '<details class="skill-source"><summary>Original SKILL.md (complete source)</summary>'
                '<pre><code>' + escape(original) + '</code></pre></details>'
            )
        article = (
            '<article class="docs-article skill-article">'
            '<p class="skill-breadcrumb"><a href="/skills">← All skills</a> / ' + escape(selected) + '</p>'
            '<div class="skill-meta">' + details + '</div>'
            '<details class="skill-frontmatter"><summary>Frontmatter metadata</summary>'
            '<pre><code>' + escape(other_metadata) + '</code></pre></details>' +
            extra_provenance +
            '<p class="skill-source-link"><a href="' + escape(download_url(skill.id, selected), quote=True) +
            '">Open original file (read-only attachment)</a></p>' +
            '<div class="skill-markdown">' + rendered + '</div>' +
            original_toggle + '</article>'
        )
        content = (
            '<div class="docs-layout skill-layout">' + sidebar + article +
            _docs_toc(toc) + '</div>'
        )
        return _page(
            title, "Read-only Agent Skill package and source content.", content,
            active="/skills", diagrams='class="skill-mermaid-fallback"' in rendered,
        )

    def skill_library(request: Request) -> Response:
        filename = request.path_params["filename"]
        allowed = {"mermaid-12.0.0.min.js", "dompurify-3.4.16.min.js", "skill-mermaid.js"}
        if filename not in allowed:
            return _error_page("Asset not found", "Asset not found.")
        try:
            data = (Path(__file__).resolve().with_name("_assets") / filename).read_bytes()
        except OSError:
            return _error_page("Asset unavailable", "Diagram library unavailable.", status_code=503)
        return Response(data, media_type="application/javascript", headers=_ASSET_HEADERS)

    def skill_asset(request: Request) -> Response:
        try:
            skill = model.skill(request.path_params["skill_id"])
            data, media_type = read_skill_image(skill, request.path_params["asset_path"])
        except ValueError:
            return _error_page("Asset not found", "Skill image not found.")
        except (OSError, RuntimeError):
            return _error_page("Asset unavailable", "Skill image unavailable.", status_code=503)
        return Response(data, media_type=media_type, headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        })

    def skill_file(request: Request) -> Response:
        try:
            skill = model.skill(request.path_params["skill_id"])
            relative = request.path_params["file_path"]
            if relative not in {str(item["path"]) for item in list_skill_files(skill)}:
                raise ValueError("outside package")
            data = _resolve_file(skill, relative).read_bytes()
        except ValueError:
            return _error_page("File not found", "Skill file not found.")
        except (OSError, RuntimeError):
            return _error_page("File unavailable", "Skill file unavailable.", status_code=503)
        return Response(data, media_type="application/octet-stream", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "attachment; filename=skill-file",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        })

    def skills(request: Request) -> Response:
        try:
            rows, reports = model.skills()
        except (OSError, RuntimeError, ValueError):
            content = '<div class="notice error" role="alert">Skills are temporarily unavailable.</div>'
        else:
            unavailable = [report["id"] for report in reports if not report.get("available", False)]
            content_only = [
                report["id"]
                for report in reports
                if report.get("available", False) and report.get("state") == "content-only"
            ]
            notices: list[str] = []
            if unavailable:
                source_names = ", ".join(escape(str(source_id)) for source_id in unavailable)
                notices.append(
                    '<div class="notice error" role="alert"><strong>Skill source unavailable.</strong> '
                    f'Could not read: {source_names}.</div>'
                )
            if content_only:
                notices.append(
                    '<div class="notice">This page shows the skill content Hypershell Reach can read. '
                    'Use the Hypershell Reach skill catalog when current agent activation matters.</div>'
                )
            table = ""
            if rows or not unavailable:
                table = _table(
                    (
                        ("name", "Name"),
                        ("category", "Category"),
                        ("source", "Source"),
                        ("description", "Description"),
                        ("provenance", "Origin"),
                    ),
                    [{**row, "name": _Link(skill_url(str(row["id"])), str(row["name"]))} for row in rows],
                    request=request,
                    search_fields=("name", "description", "category", "source", "provenance"),
                    sort_fields=("name", "category", "source", "provenance"),
                    filter_field="category",
                    filter_label="Category",
                    default_sort="name",
                )
            content = "".join(notices) + table
        return _page(
            "Skills",
            "Agent Skills available from configured sources.",
            _panel("Available skills", "Skills Hypershell Reach can read from configured sources.", content),
            active="/skills",
        )

    def help_page(_: Request) -> Response:
        try:
            content = _documentation_layout(USER_GUIDE)
        except (OSError, RuntimeError, ValueError):
            content = '<div class="notice error" role="alert">Help is temporarily unavailable.</div>'
        return _page(
            "Help",
            "Learn what Hypershell Reach shows, how to use each view and what the Web UI deliberately keeps hidden.",
            content,
        )

    def technical_help(request: Request) -> Response:
        page = technical_page(request.path_params["slug"])
        if page is None:
            return PlainTextResponse("Help page not found.", status_code=404, headers={"Cache-Control": "no-store"})
        try:
            content = _documentation_layout(page)
        except (OSError, RuntimeError, ValueError):
            content = '<div class="notice error" role="alert">Help is temporarily unavailable.</div>'
        return _page(page.title, page.description, content)

    def docs_compatibility(_: Request) -> Response:
        return RedirectResponse("/help", status_code=307)

    def docs_technical_compatibility(request: Request) -> Response:
        return RedirectResponse(f'/help/technical/{request.path_params["slug"]}', status_code=307)

    def candidates_compatibility(_: Request) -> Response:
        return RedirectResponse("/tooling#candidates", status_code=307)

    def stylesheet(_: Request) -> Response:
        return PlainTextResponse(CSS, media_type="text/css", headers=_ASSET_HEADERS)

    def javascript(_: Request) -> Response:
        return PlainTextResponse(JAVASCRIPT, media_type="text/javascript", headers=_ASSET_HEADERS)

    def product_mark(_: Request) -> Response:
        return Response(REACH_MARK_SVG, media_type="image/svg+xml", headers=_ASSET_HEADERS)

    def api_summary(_: Request) -> Response:
        skill_reports = model.skill_source_summaries()
        counts = {
            "skills": sum(int(report.get("count") or 0) for report in skill_reports if report.get("available")),
            "tools": len(model.tooling()),
            **model.operational_counts(),
        }
        payload: dict[str, Any] = {"product": "Hypershell Reach", "status": "ok", "counts": counts}
        if config.topology is not None:
            payload["topology"] = {
                "node_id": config.topology.node_id,
                "primary_node_id": config.topology.primary_node_id,
                "role": (
                    "primary"
                    if config.topology.node_id == config.topology.primary_node_id
                    else "standby"
                ),
            }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    def peers(_: Request) -> Response:
        status = peer_status(config)
        status_rows = [{"field": str(key), "value": str(value)}
                       for key, value in status.items()
                       if key not in {"sources"}]
        task_rows = []
        run_rows = []
        for item in imported_items(config, kind="task", limit=100):
            record = item["record"]
            task_rows.append({
                "origin": item["origin"],
                "id": record["id"],
                "title": record["title"],
                "status": record["status"],
                "updated_at": record["updated_at"],
                "authority": "Transferred to Home" if item.get("home_task_id") else "Read-only mirror",
                "home_task": (
                    _Link(f"/tasks/{item['home_task_id']}", item["home_task_id"])
                    if item.get("home_task_id") else "Pending"
                ),
            })
        for item in imported_items(config, kind="run", limit=100):
            record = item["record"]
            run_rows.append({
                "origin": item["origin"],
                "id": record["id"],
                "status": record["status"],
                "target": record["target"],
                "started_at": record["started_at"],
            })
        body = (
            _panel("Peer state", "Source-owned metadata, not execution authority.",
                   _mapping_table(status_rows, (("field", "Field"), ("value", "Value"))))
            + _panel("Imported Tasks", "Read-only recovery history; no automatic execution or ownership transfer.",
                     _mapping_table(task_rows, (("origin", "Source"), ("title", "Title"),
                           ("status", "Status"), ("updated_at", "Updated"),
                           ("authority", "Authority"), ("home_task", "Home Task"))))
            + _panel("Imported Runs", "Bounded, source-owned execution metadata.",
                     _mapping_table(run_rows, (("origin", "Source"), ("id", "Run"),
                           ("status", "Status"), ("target", "Target"), ("started_at", "Started"))))
        )
        return _page("Peers", "Reach replication visibility and pending handoff state.",
                     body, active="/peers")

    def api_peer_status(_: Request) -> Response:
        return JSONResponse(peer_status(config), headers={"Cache-Control": "no-store"})

    def api_peer_tasks(_: Request) -> Response:
        return JSONResponse({"items": imported_items(config, kind="task")},
                            headers={"Cache-Control": "no-store"})

    def api_peer_runs(_: Request) -> Response:
        return JSONResponse({"items": imported_items(config, kind="run")},
                            headers={"Cache-Control": "no-store"})

    def api_skills(_: Request) -> Response:
        skills, _reports = model.skills()
        fields = ("id", "name", "description", "category", "source", "source_type")
        items = [{key: item.get(key) for key in fields if key in item} for item in skills]
        return JSONResponse({"count": len(items), "items": items}, headers={"Cache-Control": "no-store"})

    def api_tools(_: Request) -> Response:
        items = model.tooling()
        return JSONResponse({"count": len(items), "items": items}, headers={"Cache-Control": "no-store"})

    def _api_records(request: Request, kind: str) -> Response:
        try:
            filters, paging = _query_options(request, kind)
            if kind == "runs":
                items = model.run_summaries(**filters, **paging)
                total = model.run_count(**filters)
            elif kind == "tasks":
                items = model.task_summaries(**filters, **paging)
                total = model.task_count(**filters)
            else:
                if model.candidate_store is None:
                    return JSONResponse({"count": 0, "total": 0, "items": [], "configured": False}, headers={"Cache-Control": "no-store"})
                _, items = model.candidates(**filters, **paging)
                total = model.candidate_count(**filters)
        except ValueError:
            return JSONResponse({"error": "invalid query parameters"}, status_code=400, headers={"Cache-Control": "no-store"})
        except (OSError, RuntimeError):
            return JSONResponse({"error": "read model temporarily unavailable"}, status_code=503, headers={"Cache-Control": "no-store"})
        return JSONResponse(
            {"count": len(items), "total": total, "items": items, "limit": paging["limit"], "offset": paging["offset"]},
            headers={"Cache-Control": "no-store"},
        )

    def api_tasks(request: Request) -> Response:
        return _api_records(request, "tasks")

    def api_runs(request: Request) -> Response:
        return _api_records(request, "runs")

    def api_candidates(request: Request) -> Response:
        return _api_records(request, "candidates")

    def health(_: Request) -> Response:
        return JSONResponse({"status": "ok", "role": "reach"}, headers={"Cache-Control": "no-store"})

    return Starlette(
        routes=[
            Route("/", home, methods=["GET"]),
            Route("/api/v1/summary", api_summary, methods=["GET"]),
            Route("/api/v1/peers", api_peer_status, methods=["GET"]),
            Route("/api/v1/peers/tasks", api_peer_tasks, methods=["GET"]),
            Route("/api/v1/peers/runs", api_peer_runs, methods=["GET"]),
            Route("/api/v1/skills", api_skills, methods=["GET"]),
            Route("/api/v1/tools", api_tools, methods=["GET"]),
            Route("/api/v1/tasks", api_tasks, methods=["GET"]),
            Route("/api/v1/runs", api_runs, methods=["GET"]),
            Route("/api/v1/candidates", api_candidates, methods=["GET"]),
            Route("/peers", peers, methods=["GET"]),
            Route("/targets", targets, methods=["GET"]),
            Route("/tooling", tooling, methods=["GET"]),
            Route("/tooling/{tool_id}", tool_detail, methods=["GET"]),
            Route("/runs", runs, methods=["GET"]),
            Route("/runs/{run_id}", run_detail, methods=["GET"]),
            Route("/tasks", tasks, methods=["GET"]),
            Route("/tasks/{task_id}", task_detail, methods=["GET"]),
            Route("/candidates/{candidate_id}", candidate_detail, methods=["GET"]),
            Route("/skills", skills, methods=["GET"]),
            Route("/skills/{skill_id}/assets/{asset_path:path}", skill_asset, methods=["GET"]),
            Route("/skills/{skill_id}/files/{file_path:path}", skill_file, methods=["GET"]),
            Route("/skills/{skill_id}", skill_detail, methods=["GET"]),
            Route("/help", help_page, methods=["GET"]),
            Route("/help/technical/{slug}", technical_help, methods=["GET"]),
            Route("/docs", docs_compatibility, methods=["GET"]),
            Route("/docs/technical/{slug}", docs_technical_compatibility, methods=["GET"]),
            Route("/candidates", candidates_compatibility, methods=["GET"]),
            Route("/assets/app.css", stylesheet, methods=["GET"]),
            Route("/assets/app.js", javascript, methods=["GET"]),
            Route("/assets/reach-mark.svg", product_mark, methods=["GET"]),
            Route("/assets/{filename}", skill_library, methods=["GET"]),
            Route("/healthz", health, methods=["GET"]),
        ]
    )
