"""
title: WikiVectors Wikipedia
author: WikiVectors
author_url: https://wikivectors.com
description: Search current English Wikipedia, get cited answers, batch-check claims, and read pages, infobox facts, and tables via WikiVectors.
version: 0.1.1
license: MIT
icon_url: https://wikivectors.com/brand/wikivectors-app-icon-1024.png
"""

import asyncio
import json
import os
from typing import Any, Awaitable, Callable, Optional

from pydantic import BaseModel, Field

_LICENSE = "Wikipedia text, CC BY-SA 4.0: cite the url."
_USER_AGENT = "wikivectors-open-webui/0.1.1 (+https://wikivectors.com)"
_UNRESERVED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def _percent_encode(text: str) -> str:
    out = []
    for byte in text.encode("utf-8"):
        ch = chr(byte)
        if ch in _UNRESERVED:
            out.append(ch)
        else:
            out.append(f"%{byte:02X}")
    return "".join(out)


def _encode_query(params: dict[str, Any]) -> str:
    parts = []
    for k, v in params.items():
        if v is None or v == "":
            continue
        parts.append(f"{_percent_encode(str(k))}={_percent_encode(str(v))}")
    return "&".join(parts)


def _pick(obj: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: obj[k] for k in keys if k in obj and obj[k] is not None and obj[k] != ""}


def _redact(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "[redacted]")
    return text


def _unquote(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1].strip()
    return val


def _clean_api_key(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    val = _unquote(raw.strip())
    if val.lower().startswith("bearer "):
        val = _unquote(val[7:].strip())
    return val


def _stdlib_http_json(
    method: str,
    url: str,
    headers: dict[str, str],
    payload: Optional[dict[str, Any]],
    timeout: float,
) -> tuple[int, Any]:
    import urllib.error
    import urllib.request

    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = getattr(resp, "status", resp.getcode())
    except urllib.error.HTTPError as err:
        status = err.code
        raw = err.read().decode("utf-8", errors="replace") if err.fp is not None else ""
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {"raw": raw}
    return status, parsed


class Tools:
    class Valves(BaseModel):
        api_key: str = Field(
            default="",
            description="WikiVectors API key (wv_live_...). Get a free key (1,000 searches/month) at https://wikivectors.com. Falls back to WIKIVECTORS_KEY or WIKIVECTORS_API_KEY env var if left blank.",
            json_schema_extra={"input": {"type": "password"}},
        )
        base_url: str = Field(
            default="https://wikivectors.com",
            description="WikiVectors API base URL.",
        )
        default_limit: int = Field(
            default=5,
            ge=1,
            le=20,
            description="Default number of Wikipedia passages returned by search_wikipedia (1-20).",
        )
        emit_citations: bool = Field(
            default=True,
            description="Emit clickable Wikipedia revision citations into Open WebUI chat messages.",
        )
        timeout_seconds: float = Field(
            default=20.0,
            ge=1.0,
            le=60.0,
            description="HTTP timeout in seconds per API call (batch checks scale automatically).",
        )

    class UserValves(BaseModel):
        api_key: str = Field(
            default="",
            description="Optional personal WikiVectors API key (overrides the shared Valve key when set).",
            json_schema_extra={"input": {"type": "password"}},
        )

    def __init__(self) -> None:
        self.valves = self.Valves()

    def _resolve_api_key(self, __user__: Optional[dict] = None) -> str:
        if isinstance(__user__, dict):
            user_valves = __user__.get("valves")
            if user_valves is not None:
                user_key = _clean_api_key(getattr(user_valves, "api_key", ""))
                if user_key:
                    return user_key
        valve_key = _clean_api_key(self.valves.api_key)
        if valve_key:
            return valve_key
        return (
            _clean_api_key(os.environ.get("WIKIVECTORS_KEY", ""))
            or _clean_api_key(os.environ.get("WIKIVECTORS_API_KEY", ""))
        )

    def _base_url(self) -> str:
        raw = (self.valves.base_url or "https://wikivectors.com").strip()
        return raw.rstrip("/") or "https://wikivectors.com"

    async def _emit(
        self,
        emitter: Optional[Callable[[dict], Awaitable[None]]],
        event: dict[str, Any],
    ) -> None:
        if emitter is not None:
            await emitter(event)

    async def _emit_status(
        self,
        emitter: Optional[Callable[[dict], Awaitable[None]]],
        description: str,
        done: bool,
    ) -> None:
        await self._emit(
            emitter,
            {
                "type": "status",
                "data": {"description": description, "done": done},
            },
        )

    async def _emit_citation(
        self,
        emitter: Optional[Callable[[dict], Awaitable[None]]],
        title: str,
        section: str,
        text: str,
        url: str,
        seen: set[tuple[str, str]],
    ) -> None:
        if not self.valves.emit_citations or emitter is None or not url:
            return
        snippet = (text or "").strip()
        key = (url, snippet[:160])
        if key in seen:
            return
        seen.add(key)
        label = f"{title} — {section}" if section else title
        await self._emit(
            emitter,
            {
                "type": "citation",
                "data": {
                    "document": [snippet or label],
                    "metadata": [{"source": url, "name": label, "url": url}],
                    "source": {"name": label, "id": url, "url": url},
                },
            },
        )

    async def _http_json(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        payload: Optional[dict[str, Any]],
        timeout: float,
    ) -> tuple[int, Any]:
        sandbox_http = globals().get("http_request")
        if callable(sandbox_http):
            resp = await sandbox_http(
                method,
                url,
                headers=headers,
                json=payload,
            )
            status = int(resp.get("status", 0))
            parsed = resp.get("json")
            if parsed is None:
                text = resp.get("text") or ""
                try:
                    parsed = json.loads(text) if text else {}
                except json.JSONDecodeError:
                    parsed = {"raw": text}
            return status, parsed
        return await asyncio.to_thread(_stdlib_http_json, method, url, headers, payload, timeout)

    async def _call_api(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
        __user__: Optional[dict] = None,
    ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
        api_key = self._resolve_api_key(__user__)
        if not api_key:
            return None, (
                "WikiVectors API key is not configured. Set api_key in the tool's Valves "
                "(or WIKIVECTORS_KEY / WIKIVECTORS_API_KEY). Get a free key (1,000 searches/month) at https://wikivectors.com."
            )
        url = self._base_url() + path
        if params:
            qs = _encode_query(params)
            if qs:
                url = f"{url}?{qs}"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req_timeout = float(timeout if timeout is not None else self.valves.timeout_seconds)
        try:
            status, body = await self._http_json(method, url, headers, payload, req_timeout)
        except Exception as exc:
            msg = _redact(str(exc), api_key)
            return None, f"WikiVectors request failed: {msg}"

        if status < 200 or status >= 300:
            err_msg = ""
            if isinstance(body, dict):
                err_obj = body.get("error")
                if isinstance(err_obj, dict):
                    err_msg = str(err_obj.get("message") or err_obj.get("code") or "")
                elif isinstance(body.get("raw"), str):
                    err_msg = body["raw"][:200]
            err_msg = _redact(err_msg or "Request failed", api_key)
            return None, f"WikiVectors API error ({status}): {err_msg}"

        if not isinstance(body, dict):
            return None, "WikiVectors API returned an unexpected response."
        return body, None

    async def search_wikipedia(
        self,
        query: str,
        limit: int = 0,
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Search current English Wikipedia by meaning and keywords, returning ranked paragraphs with page links and exact revision permalinks (updated within the hour).

        :param query: Plain-English question or topic to search on Wikipedia.
        :param limit: Number of passages to return (1-20). Pass 0 to use the configured default.
        :return: JSON string containing matching Wikipedia passages and CC BY-SA attribution.
        """
        q = (query or "").strip()
        if not q:
            return "Query must not be empty."
        k = self.valves.default_limit if limit <= 0 else min(max(1, int(limit)), 20)
        await self._emit_status(__event_emitter__, f"Searching Wikipedia for: {q}", False)
        data, err = await self._call_api("POST", "/v1/search", payload={"query": q, "limit": k}, __user__=__user__)
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia search failed", True)
            return err

        results = []
        seen: set[tuple[str, str]] = set()
        for item in data.get("results") or []:
            cleaned = _pick(item, ("title", "section", "text", "url", "permalink", "revision_id", "score"))
            results.append(cleaned)
            link = cleaned.get("permalink") or cleaned.get("url") or ""
            await self._emit_citation(
                __event_emitter__,
                cleaned.get("title", "Wikipedia"),
                cleaned.get("section", ""),
                cleaned.get("text", ""),
                link,
                seen,
            )

        await self._emit_status(
            __event_emitter__,
            f"Found {len(results)} Wikipedia passage{'s' if len(results) != 1 else ''}",
            True,
        )
        return json.dumps({"results": results, "license": _LICENSE}, ensure_ascii=False)

    async def answer_from_wikipedia(
        self,
        question: str,
        options: Optional[list[str]] = None,
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Answer a factual question directly from current English Wikipedia with cited passages, or report answered=false when Wikipedia does not support an answer.

        :param question: Plain-English factual question to answer from Wikipedia.
        :param options: Optional list of candidate answers to choose from.
        :return: JSON string containing answered, answer, cited sources, and CC BY-SA attribution.
        """
        q = (question or "").strip()
        if not q:
            return "Question must not be empty."
        payload: dict[str, Any] = {"query": q}
        if options:
            payload["options"] = list(options)
        await self._emit_status(__event_emitter__, f"Checking Wikipedia: {q}", False)
        data, err = await self._call_api("POST", "/v1/answer", payload=payload, __user__=__user__)
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia answer failed", True)
            return err

        sources = []
        seen: set[tuple[str, str]] = set()
        for s in data.get("sources") or []:
            cleaned = _pick(s, ("title", "section", "text", "url", "permalink", "revision_id"))
            sources.append(cleaned)
            link = cleaned.get("permalink") or cleaned.get("url") or ""
            await self._emit_citation(
                __event_emitter__,
                cleaned.get("title", "Wikipedia"),
                cleaned.get("section", ""),
                cleaned.get("text", ""),
                link,
                seen,
            )

        out: dict[str, Any] = {
            "answered": bool(data.get("answered")),
            "answer": data.get("answer"),
            "sources": sources,
            "license": _LICENSE,
        }
        if data.get("detail"):
            out["detail"] = data["detail"]

        status_msg = "Answered from Wikipedia" if out["answered"] else "No supported Wikipedia answer found"
        await self._emit_status(__event_emitter__, status_msg, True)
        return json.dumps(out, ensure_ascii=False)

    async def check_wikipedia_claims(
        self,
        checks_json: str,
        default_type: str = "",
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Fact-check 1 to 10 typed claims or questions against current English Wikipedia in a single call, returning typed values and cited passages.

        :param checks_json: JSON array of 1 to 10 check objects (each with question, optional name, type in yes_no/choice/number/text, and options for choice) or question strings.
        :param default_type: Optional default check type (yes_no, choice, number, or text) applied to items without a type.
        :return: JSON string containing each check's typed value, answer, and cited Wikipedia sources.
        """
        try:
            raw_checks = json.loads(checks_json) if isinstance(checks_json, str) else checks_json
        except json.JSONDecodeError as exc:
            return f"Invalid JSON for checks_json: {exc.msg}"

        if not isinstance(raw_checks, list) or not (1 <= len(raw_checks) <= 10):
            return "checks_json must be a JSON array with 1 to 10 checks."

        normalized = []
        dtype = (default_type or "").strip()
        for item in raw_checks:
            if isinstance(item, str):
                entry: dict[str, Any] = {"question": item}
            elif isinstance(item, dict):
                entry = {k: v for k, v in item.items() if v is not None}
            else:
                return "Each check in checks_json must be a string or an object with a question field."
            if not str(entry.get("question") or "").strip():
                return "Each check must include a non-empty question."
            if dtype and not entry.get("type"):
                entry["type"] = dtype
            normalized.append(entry)

        await self._emit_status(
            __event_emitter__,
            f"Fact-checking {len(normalized)} claim{'s' if len(normalized) != 1 else ''} on Wikipedia",
            False,
        )
        batch_timeout = max(float(self.valves.timeout_seconds), 60.0 + 6.0 * len(normalized))
        data, err = await self._call_api(
            "POST",
            "/v1/answer",
            payload={"checks": normalized},
            timeout=batch_timeout,
            __user__=__user__,
        )
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia claim check failed", True)
            return err

        seen: set[tuple[str, str]] = set()
        checks_out = []
        for chk in data.get("checks") or []:
            c_sources = []
            for s in chk.get("sources") or []:
                cleaned = _pick(s, ("ref", "title", "section", "text", "url", "permalink", "revision_id"))
                c_sources.append(cleaned)
                link = cleaned.get("permalink") or cleaned.get("url") or ""
                await self._emit_citation(
                    __event_emitter__,
                    cleaned.get("title", "Wikipedia"),
                    cleaned.get("section", ""),
                    cleaned.get("text", ""),
                    link,
                    seen,
                )
            entry_out = {
                **_pick(chk, ("name", "question", "type", "answered", "answer", "detail", "no_answer_reason")),
                "value": chk.get("value"),
                "sources": c_sources,
            }
            checks_out.append(entry_out)

        await self._emit_status(__event_emitter__, f"Checked {len(checks_out)} claims on Wikipedia", True)
        return json.dumps(
            {"answered": data.get("answered"), "checks": checks_out, "license": _LICENSE},
            ensure_ascii=False,
        )

    async def get_wikipedia_page(
        self,
        title: str,
        full: bool = False,
        as_of: str = "",
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Look up a Wikipedia page by exact title (follows redirects) to read its summary, full sectioned text, or a historical revision as_of a date.

        :param title: Exact Wikipedia article title (for example, "Ada Lovelace" or "Mount Fuji").
        :param full: Set true to return every section and paragraph of the page instead of only the opening summary.
        :param as_of: Optional ISO date or timestamp (for example, "2020-06-01") to fetch the page as it stood on that date.
        :return: JSON string containing the page content, revision metadata, and CC BY-SA attribution.
        """
        t = (title or "").strip()
        if not t:
            return "Title must not be empty."
        payload: dict[str, Any] = {"titles": [t]}
        if full:
            payload["full"] = True
        if (as_of or "").strip():
            payload["as_of"] = as_of.strip()

        await self._emit_status(__event_emitter__, f"Reading Wikipedia page: {t}", False)
        data, err = await self._call_api("POST", "/v1/pages", payload=payload, __user__=__user__)
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia page lookup failed", True)
            return err

        pages_out = []
        seen: set[tuple[str, str]] = set()
        for page in data.get("pages") or []:
            cleaned = _pick(
                page,
                (
                    "query",
                    "found",
                    "title",
                    "redirected_from",
                    "description",
                    "text",
                    "sections",
                    "passages",
                    "url",
                    "permalink",
                    "revision_id",
                    "revised_at",
                    "reason",
                ),
            )
            pages_out.append(cleaned)
            if cleaned.get("found"):
                link = cleaned.get("permalink") or cleaned.get("url") or ""
                await self._emit_citation(
                    __event_emitter__,
                    cleaned.get("title", t),
                    "",
                    cleaned.get("text", ""),
                    link,
                    seen,
                )

        await self._emit_status(__event_emitter__, f"Loaded Wikipedia page: {t}", True)
        return json.dumps({"pages": pages_out, "license": _LICENSE}, ensure_ascii=False)

    async def get_wikipedia_facts(
        self,
        title: str,
        as_of: str = "",
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Fetch structured infobox facts (birth date, founders, headquarters, population, dates, etc.) for a Wikipedia article.

        :param title: Exact Wikipedia article title (for example, "Ada Lovelace" or "Tokyo").
        :param as_of: Optional ISO date or timestamp (for example, "2020-06-01") for a historical revision's infobox.
        :return: JSON string containing structured infobox facts, revision permalink, and CC BY-SA attribution.
        """
        t = (title or "").strip()
        if not t:
            return "Title must not be empty."
        params = {"as_of": as_of.strip()} if (as_of or "").strip() else None
        await self._emit_status(__event_emitter__, f"Fetching Wikipedia facts: {t}", False)
        data, err = await self._call_api(
            "GET",
            f"/v1/pages/{_percent_encode(t)}/facts",
            params=params,
            __user__=__user__,
        )
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia facts lookup failed", True)
            return err

        out = {
            **_pick(
                data,
                (
                    "found",
                    "title",
                    "redirected_from",
                    "description",
                    "status",
                    "url",
                    "permalink",
                    "revision_id",
                    "revised_at",
                    "reason",
                ),
            ),
            "license": _LICENSE,
        }
        ib = data.get("infobox")
        if isinstance(ib, dict):
            if isinstance(ib.get("facts"), list):
                out["infobox"] = {
                    **_pick(ib, ("type", "name")),
                    "facts": [_pick(f, ("section", "label", "value", "date")) for f in ib["facts"]],
                }
            else:
                out["infobox"] = ib

        if out.get("found"):
            link = out.get("permalink") or out.get("url") or ""
            summary = out.get("description") or f"Infobox facts for {out.get('title', t)}"
            await self._emit_citation(__event_emitter__, out.get("title", t), "Infobox", summary, link, set())

        await self._emit_status(__event_emitter__, f"Loaded Wikipedia facts: {t}", True)
        return json.dumps(out, ensure_ascii=False)

    async def get_wikipedia_tables(
        self,
        title: str,
        table: int = 0,
        __user__: Optional[dict] = None,
        __event_emitter__: Optional[Callable[[dict], Awaitable[None]]] = None,
    ) -> str:
        """
        Fetch structured data tables (columns and rows) from a Wikipedia article.

        :param title: Exact Wikipedia article title containing data tables.
        :param table: Optional 1-based table number to fetch only that table. Pass 0 to return all tables on the page.
        :return: JSON string containing tables (section, caption, columns, rows), revision permalink, and CC BY-SA attribution.
        """
        t = (title or "").strip()
        if not t:
            return "Title must not be empty."
        params = {"table": int(table)} if table and int(table) > 0 else None
        await self._emit_status(__event_emitter__, f"Fetching Wikipedia tables: {t}", False)
        data, err = await self._call_api(
            "GET",
            f"/v1/pages/{_percent_encode(t)}/tables",
            params=params,
            __user__=__user__,
        )
        if err:
            await self._emit_status(__event_emitter__, "Wikipedia tables lookup failed", True)
            return err

        out = {
            **_pick(
                data,
                (
                    "found",
                    "title",
                    "redirected_from",
                    "status",
                    "tables_total",
                    "url",
                    "permalink",
                    "revision_id",
                    "revised_at",
                    "reason",
                ),
            ),
            "tables": data.get("tables") or [],
            "license": _LICENSE,
        }
        if out.get("found"):
            link = out.get("permalink") or out.get("url") or ""
            summary = f"{len(out['tables'])} Wikipedia table(s) from {out.get('title', t)}"
            await self._emit_citation(__event_emitter__, out.get("title", t), "Tables", summary, link, set())

        await self._emit_status(__event_emitter__, f"Loaded Wikipedia tables: {t}", True)
        return json.dumps(out, ensure_ascii=False)
