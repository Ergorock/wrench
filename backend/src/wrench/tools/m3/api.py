"""Appel d'un service IPS M3 (SOAP/XML ou REST) avec la session Foundation."""

import csv
import json
import re
import time
from xml.dom import minidom
from xml.parsers.expat import ExpatError

import requests
from pydantic import BaseModel

from wrench.sdk import ToolError
from wrench.tools.m3.session import USER_AGENT, RequestMatcher, Session

PORTAL_PATH = "/foundation-admin-ui/"
DEFAULT_PATH = "/ips/service/"
CSRF_HEADER = "fnd-csrf-token"
# Gérés par la session ou par `requests` : l'utilisateur ne peut pas les forcer.
_RESERVED = {"cookie", "host", "content-length"}
# Valeur type d'un payload généré (SoapUI…) : `string(4)`, `decimal(3,0)`, `boolean`.
_PLACEHOLDER = re.compile(
    r"(string|decimal|int|integer|long|short|double|float|boolean|date|dateTime|time)(\(.*\))?",
    re.IGNORECASE,
)


class ApiResult(BaseModel):
    status: int
    reason: str
    elapsed_ms: int
    content_type: str
    body: str


class Field(BaseModel):
    key: str  # nom de colonne CSV : nom local de l'élément, suffixé _2, _3… s'il se répète
    path: str
    value: str  # vide pour une valeur type (voir hint)
    hint: str  # la valeur type du payload, ex. `string(4)`


def _parse(body: str) -> minidom.Document:
    try:
        return minidom.parseString(body.strip().encode("utf-8"))
    except ExpatError as exc:
        raise ToolError("invalid_xml", f"Invalid XML: {exc}") from exc


def _leaves(dom: minidom.Document) -> list[tuple[str, minidom.Element]]:
    """Éléments sans élément enfant, dans l'ordre du document, avec leur clé."""
    seen: dict[str, int] = {}
    leaves = []
    for el in dom.getElementsByTagName("*"):
        if any(c.nodeType == c.ELEMENT_NODE for c in el.childNodes):
            continue
        name = el.localName or el.tagName
        seen[name] = seen.get(name, 0) + 1
        leaves.append((name if seen[name] == 1 else f"{name}_{seen[name]}", el))
    return leaves


def _text(el: minidom.Element) -> str:
    # CDATASection hérite de Text : un seul isinstance couvre les deux.
    return "".join(c.data for c in el.childNodes if isinstance(c, minidom.Text))


def extract_fields(body: str) -> list[Field]:
    """Champs variables d'un payload XML : ses éléments feuilles. Vide si ce n'est pas du XML."""
    if not body.strip().startswith("<"):
        return []
    fields = []
    for key, el in _leaves(_parse(body)):
        parents = []
        node = el.parentNode
        while node is not None and node.nodeType == node.ELEMENT_NODE:
            parents.append(node.tagName)
            node = node.parentNode
        text = _text(el)
        hint = text if _PLACEHOLDER.fullmatch(text.strip()) else ""
        path = "/".join([*reversed(parents), el.tagName])
        fields.append(Field(key=key, path=path, value="" if hint else text, hint=hint.strip()))
    return fields


def fill(body: str, values: dict[str, str]) -> str:
    """Payload avec les valeurs données. Un champ vide, ou resté à sa valeur type, est omis
    (les éléments optionnels ne sont pas envoyés vides) ; les autres champs sont inchangés."""
    if not body.strip().startswith("<"):
        return body
    dom = _parse(body)
    leaves = dict(_leaves(dom))
    for key in values:
        if key not in leaves:
            raise ToolError("unknown_field", f"Unknown field: {key}")
    for key, el in leaves.items():
        value = values.get(key, _text(el))
        if value == "" or (key not in values and _PLACEHOLDER.fullmatch(value.strip())):
            parent = el.parentNode
            if parent is not None and parent is not dom:
                parent.removeChild(el)
        elif key in values:
            while el.firstChild is not None:
                el.removeChild(el.firstChild)
            el.appendChild(dom.createTextNode(value))
    root = dom.documentElement
    if root is None:
        raise ToolError("invalid_xml", "Invalid XML: no root element")
    return root.toxml()


def parse_csv(text: str, keys: set[str]) -> tuple[list[str], list[dict[str, str]]]:
    """CSV (`;`, tabulation ou `,`) : première ligne = noms de champs, une ligne = un appel."""
    lines = [line for line in text.lstrip("﻿").splitlines() if line.strip()]
    if len(lines) < 2:
        raise ToolError("empty_csv", "CSV needs a header and at least one row")
    delimiter = next((d for d in ";	," if d in lines[0]), ";")
    rows = list(csv.reader(lines, delimiter=delimiter))
    header = [h.strip() for h in rows[0]]
    unknown = [h for h in header if h not in keys]
    if unknown:
        raise ToolError("unknown_column", f"Unknown column: {unknown[0]}")
    return header, [dict(zip(header, row, strict=False)) for row in rows[1:]]


def portal_url(base_url: str) -> str:
    return base_url.strip().rstrip("/") + PORTAL_PATH


def matcher() -> RequestMatcher:
    # Seule une requête de l'interface connectée porte le jeton : la mire de connexion n'en a pas.
    return RequestMatcher("", CSRF_HEADER)


def check_path(path: str) -> str:
    """Chemin sur l'hôte de la session : jamais une autre URL (la session n'est valable que là)."""
    path = path.strip()
    if not path.startswith("/") or path.startswith("//") or "://" in path or "\\" in path:
        raise ToolError("invalid_path", "Path must start with a single /")
    return path


def parse_headers(text: str) -> dict[str, str]:
    """Une ligne `Nom: valeur` par en-tête ; les lignes vides sont ignorées."""
    headers: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        name = name.strip()
        if not sep or not name:
            raise ToolError("invalid_header", f"Invalid header: {line.strip()[:80]}")
        if name.lower() not in _RESERVED:
            headers[name] = value.strip()
    return headers


def pretty(body: str, content_type: str) -> str:
    """XML ou JSON indenté ; le texte brut si ce n'est ni l'un ni l'autre."""
    text = body.strip()
    try:
        if text.startswith("<"):
            dom = minidom.parseString(text.encode("utf-8"))
            lines = dom.toprettyxml(indent="  ").splitlines()
            return "\n".join(line for line in lines if line.strip())
        if "json" in content_type or text[:1] in "{[":
            return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except (ExpatError, ValueError):
        pass
    return body


def send(
    session: Session,
    method: str,
    path: str,
    body: str,
    content_type: str,
    headers: dict[str, str],
    http: requests.Session | None = None,
) -> ApiResult:
    """Un code HTTP d'erreur (dont le SOAP Fault en 500) est un résultat à afficher, sauf
    401/403 qui signifient une session expirée."""
    merged = {
        "Accept": "application/json, text/plain, */*",
        "Origin": session.base_url,
        "Referer": session.base_url + PORTAL_PATH,
        "User-Agent": USER_AGENT,
        "Content-Type": content_type,
        **session.headers,
        **headers,
    }
    start = time.monotonic()
    try:
        resp = (http or requests).request(
            method,
            session.base_url + check_path(path),
            data=body.encode("utf-8") if body else None,
            headers=merged,
            cookies=session.cookies,
            timeout=120,
        )
    except requests.RequestException as exc:
        raise ToolError("network_error", f"Network error: {exc}") from exc
    if resp.status_code in (401, 403):
        raise ToolError("session_expired", f"HTTP {resp.status_code}")
    kind = resp.headers.get("Content-Type", "")
    return ApiResult(
        status=resp.status_code,
        reason=resp.reason or "",
        elapsed_ms=int((time.monotonic() - start) * 1000),
        content_type=kind,
        body=pretty(resp.text, kind),
    )
