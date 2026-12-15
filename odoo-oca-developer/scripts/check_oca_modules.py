#!/usr/bin/env python3
"""Verify that OCA repositories and modules exist and are migrated to an Odoo version.

Deterministic check of a list of OCA modules (typically proposed by a model in a design or demo plan): the repository
exists, it has the version branch, the module is in that branch and its manifest is installable (migrated). When a module
is not where it was placed, PyPI (where the OCA publishes every addon as odoo-addon-<name>) tells which repository really
holds it and whether there is a release for the version; a module of Odoo itself is reported as core, not OCA. A module that
is not migrated but is installable in one of the 3 previous versions is a migration candidate (⚠️), not a dead end: if it
brings value, propose migrating it. Repositories and modules found are markdown links to GitHub.

Only public names leave the machine (repository, module, version), sent to raw.githubusercontent.com, api.github.com and
pypi.org. Answers are cached for a day (--cache, default ~/.cache/odoo-oca-developer/oca-check.json).

Usage:
  check_oca_modules.py --version 19.0 OCA/sale-workflow/sale_order_type OCA/contract
  check_oca_modules.py --version 19 --text-file plan.md   # finds the OCA/<repo> lines and their `modules` in a text
  check_oca_modules.py --version 19 --lang es ...         # table in Spanish

Exit code 0 when the check ran (read the OCA_CHECK line for the result), 2 on invalid arguments.
"""
import argparse
import ast
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAW = "https://raw.githubusercontent.com"
API = "https://api.github.com"
PYPI = "https://pypi.org/pypi"
USER_AGENT = "oca-module-check/1.0"
TIMEOUT = 15
CACHE_TTL = 24 * 3600
MAX_ITEMS = 40
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
MODULE = re.compile(r"^[a-z0-9][a-z0-9_]{1,79}$")
VERSION = re.compile(r"^(1\d|2\d)(?:\.0)?$")
# In a text: "OCA/sale-workflow" (or OCA/sale-workflow/sale_order_type) and, on the same line, `module` names or a
# "(module, module)" / "→ module, module" / ": module" list right after the repository.
# Not inside a URL: GitHub URLs of the OCA are read first as OCA/<repo>[/<module>] (GITHUB_OCA_URL), other hosts are ignored.
REPO_IN_TEXT = re.compile(r"(?<![\w/.-])OCA/([A-Za-z0-9][A-Za-z0-9_.-]*[A-Za-z0-9])(?:/([a-z0-9_]+))?")
GITHUB_OCA_URL = re.compile(r"https?://github\.com/OCA/([A-Za-z0-9][A-Za-z0-9_.-]*?)(?:\.git)?"
                            r"(?:/tree/[^/\s)\]>]+(?:/([a-z0-9_]+))?)?(?=[/\s)\]>#?]|$)[^\s)\]>]*")
TICKED = re.compile(r"`([a-z][a-z0-9_]{2,79})`")
LISTED = re.compile(r"^[\s*`|]*(?:\(|→|->|:)\s*([a-z0-9_, ]+)")
GITHUB = "https://github.com"
PREVIOUS = 3  # earlier versions where a module not yet migrated still counts as a migration candidate

OK, WARN, FAIL, UNKNOWN = "✅", "⚠️", "❌", "❔"
TEXT = {
    "en": {
        "branch_ok": "the repository exists and has the {v} branch",
        "no_branch": "the repository exists but has no {v} branch",
        "no_repo": "the repository does not exist in the OCA",
        "unknown": "cannot be verified now (offline or GitHub rate limit)",
        "migrated": "migrated to {v}", "manifest_version": " (version {m})",
        "not_installable": "in the {v} branch but not installable: migration pending",
        "candidate": "not migrated to {v}; available in {p}: migration candidate",
        "candidate_pending": "in the {v} branch but not installable; installable in {p}: migration candidate",
        "elsewhere_candidate": "not in {r}: it is in OCA/{o}, not migrated to {v}; available in {p}: migration candidate",
        "branch_older": "the repository has no {v} branch yet; latest branch {p}: its modules need migration",
        "core": "standard Odoo module (core), not OCA",
        "elsewhere": "not in {r}: it is in OCA/{o}, migrated to {v}",
        "elsewhere_pending": "not in {r}: it is in OCA/{o}, {v} branch not migrated",
        "elsewhere_missing": "not in {r}: it belongs to OCA/{o} and is not migrated to {v}{l}",
        "latest": "; latest release {s}",
        "not_migrated": "not migrated to {v}{l}",
        "nowhere": "not in {r} for {v} and not published by the OCA",
        "header": "| Repository | Module | {v} branch |",
        "more": "{n} more items not checked (at most {m} per call).",
        "none": "No OCA repositories or modules to check.",
    },
    "es": {
        "branch_ok": "el repositorio existe y tiene rama {v}",
        "no_branch": "el repositorio existe pero no tiene rama {v}",
        "no_repo": "el repositorio no existe en OCA",
        "unknown": "no verificable ahora (sin conexión o límite de GitHub)",
        "migrated": "migrado a {v}", "manifest_version": " (versión {m})",
        "not_installable": "está en la rama {v} pero no es instalable: migración pendiente",
        "candidate": "no está migrado a {v}; disponible en {p}: candidato a migración",
        "candidate_pending": "está en la rama {v} pero no es instalable; instalable en {p}: candidato a migración",
        "elsewhere_candidate": "no está en {r}: es de OCA/{o}, sin migrar a {v}; disponible en {p}: candidato a migración",
        "branch_older": "el repositorio aún no tiene rama {v}; última rama {p}: sus módulos requieren migración",
        "core": "es un módulo estándar de Odoo (core), no de OCA",
        "elsewhere": "no está en {r}: está en OCA/{o}, migrado a {v}",
        "elsewhere_pending": "no está en {r}: está en OCA/{o}, rama {v} sin migrar",
        "elsewhere_missing": "no está en {r}: es de OCA/{o} y no está migrado a {v}{l}",
        "latest": "; última versión publicada {s}",
        "not_migrated": "no está migrado a {v}{l}",
        "nowhere": "no existe en {r} para {v} ni está publicado por la OCA",
        "header": "| Repositorio | Módulo | Rama {v} |",
        "more": "{n} elementos más sin comprobar (máximo {m} por llamada).",
        "none": "No hay repositorios ni módulos OCA que comprobar.",
    },
}


class Web:
    """GET with a small on-disk cache. Only 200 and 404 answers are cached; anything else counts as unknown."""

    def __init__(self, cache_path=None):
        self.cache_path = Path(cache_path) if cache_path else None
        self.cache = {}
        if self.cache_path and self.cache_path.is_file():
            try:
                self.cache = {url: entry for url, entry in json.loads(self.cache_path.read_text()).items()
                              if time.time() - entry[2] < CACHE_TTL}
            except (OSError, ValueError, TypeError, IndexError, AttributeError):
                self.cache = {}

    def get(self, url):
        """(status, text); status None when the service could not be reached or refused (rate limit)."""
        if url in self.cache:
            return self.cache[url][0], self.cache[url][1]
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                status, text = response.status, response.read(400000).decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            status, text = error.code, ""
        except (urllib.error.URLError, TimeoutError, OSError):
            return None, ""
        if status not in (200, 404):
            return None, ""
        self.cache[url] = [status, text, time.time()]
        return status, text

    def save(self):
        if not self.cache_path:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self.cache))
        except OSError:
            pass


def installable(manifest):
    """(installable, version) of a __manifest__.py text; installable defaults to True as in Odoo."""
    try:
        data = ast.literal_eval(manifest.strip())
        if isinstance(data, dict):
            return bool(data.get("installable", True)), str(data.get("version", ""))
    except (ValueError, SyntaxError):
        pass
    found = re.search(r"""["']installable["']\s*:\s*(True|False)""", manifest)
    version = re.search(r"""["']version["']\s*:\s*["']([^"']+)["']""", manifest)
    return (found is None or found.group(1) == "True"), (version.group(1) if version else "")


def branch_status(web, repo, version):
    """"ok", "no_branch", "no_repo" or None (unknown)."""
    status, _ = web.get(f"{RAW}/OCA/{repo}/{version}/README.md")
    if status == 200:
        return "ok"
    status, _ = web.get(f"{API}/repos/OCA/{repo}/branches/{version}")
    if status == 200:
        return "ok"
    status, _ = web.get(f"{API}/repos/OCA/{repo}")
    return {200: "no_branch", 404: "no_repo"}.get(status)


def pypi(web, module, version):
    """(repository named by the package, has a release for the version, latest series) or None."""
    status, text = web.get(f"{PYPI}/odoo-addon-{module.replace('_', '-')}/json")
    if status != 200:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    info = data.get("info") or {}
    urls = [info.get("home_page") or ""] + list((info.get("project_urls") or {}).values())
    repo = None
    for url in urls:
        found = re.search(r"github\.com/OCA/([A-Za-z0-9_.-]+?)(?:\.git)?(?:/|$)", url or "")
        if found:
            repo = found.group(1)
            break
    releases = list(data.get("releases") or {})
    series = sorted({r.split(".")[0] for r in releases if re.match(r"^\d+\.0\.", r)}, key=int)
    return repo, any(r.startswith(version + ".") for r in releases), (f"{series[-1]}.0" if series else "")


def previous_versions(version, count=PREVIOUS):
    """The `count` major versions before `version` ("19.0" -> 18.0, 17.0, 16.0)."""
    major = int(version.split(".")[0])
    return [f"{major - n}.0" for n in range(1, count + 1) if major - n >= 8]


def manifest_file(version):
    """__manifest__.py since 10.0, __openerp__.py before."""
    return "__manifest__.py" if int(version.split(".")[0]) >= 10 else "__openerp__.py"


def available_before(web, repo, module, version):
    """(most recent previous version where the module is installable in the repository or None, whether some answer could
    not be obtained). A rate limit or a network error is not a "no": the caller reports it as not verifiable."""
    unknown = False
    for older in previous_versions(version):
        status, text = web.get(f"{RAW}/OCA/{repo}/{older}/{module}/{manifest_file(older)}")
        if status == 200 and installable(text)[0]:
            return older, False
        unknown = unknown or status is None
    return None, unknown


def branch_before(web, repo, version):
    """Most recent of the previous versions that has a branch in the repository, or None."""
    for older in previous_versions(version):
        status, _ = web.get(f"{RAW}/OCA/{repo}/{older}/README.md")
        if status == 200:
            return older
    return None


def repo_url(repo, branch=None):
    return f"{GITHUB}/OCA/{repo}" + (f"/tree/{branch}" if branch else "")


def module_url(repo, branch, module):
    return f"{GITHUB}/OCA/{repo}/tree/{branch}/{module}"


def check(web, repo, module, version, lang="en"):
    """One row: (repository, module, mark, explanation, links). links holds the GitHub URLs of what was found:
    {"repo": url or None, "module": url or None}; nothing is linked that the check did not see."""
    t = TEXT[lang]
    shown = f"OCA/{repo}" if repo else "—"

    def row(mark, note, repo_link=None, module_link=None):
        return shown, module or "", mark, note, {"repo": repo_link, "module": module_link}

    if not module:
        status = branch_status(web, repo, version)
        if status == "ok":
            return row(OK, t["branch_ok"].format(v=version), repo_url(repo, version))
        if status == "no_branch":
            older = branch_before(web, repo, version)
            if older:
                return row(WARN, t["branch_older"].format(v=version, p=older), repo_url(repo, older))
            return row(FAIL, t["no_branch"].format(v=version), repo_url(repo))
        if status == "no_repo":
            return row(FAIL, t["no_repo"].format(v=version))
        return row(UNKNOWN, t["unknown"])
    unreachable = False
    if repo:
        status, text = web.get(f"{RAW}/OCA/{repo}/{version}/{module}/__manifest__.py")
        if status == 200:
            ready, manifest_version = installable(text)
            if ready:
                extra = t["manifest_version"].format(m=manifest_version) if manifest_version else ""
                return row(OK, t["migrated"].format(v=version) + extra, repo_url(repo, version), module_url(repo, version, module))
            older, _ = available_before(web, repo, module, version)
            if older:
                return row(WARN, t["candidate_pending"].format(v=version, p=older), repo_url(repo, version),
                           module_url(repo, older, module))
            return row(WARN, t["not_installable"].format(v=version), repo_url(repo, version), module_url(repo, version, module))
        unreachable = status is None
    status, _ = web.get(f"{RAW}/odoo/odoo/{version}/addons/{module}/__manifest__.py")
    if status == 200:
        return row(FAIL, t["core"], None, f"{GITHUB}/odoo/odoo/tree/{version}/addons/{module}")
    package = pypi(web, module, version)
    latest = t["latest"].format(s=package[2]) if package and package[2] else ""
    if package and package[0] and package[0] != repo:
        other = package[0]
        status, text = web.get(f"{RAW}/OCA/{other}/{version}/{module}/__manifest__.py")
        if status == 200 and installable(text)[0]:
            return row(FAIL, t["elsewhere"].format(r=shown, o=other, v=version), None, module_url(other, version, module))
        older, unknown = available_before(web, other, module, version)
        if older:
            return row(WARN, t["elsewhere_candidate"].format(r=shown, o=other, v=version, p=older), None,
                       module_url(other, older, module))
        if unknown or status is None:
            return row(UNKNOWN, t["unknown"])
        if status == 200:
            return row(FAIL, t["elsewhere_pending"].format(r=shown, o=other, v=version), None, module_url(other, version, module))
        return row(FAIL, t["elsewhere_missing"].format(r=shown, o=other, v=version, l=latest))
    if repo:
        older, unknown = (None, True) if unreachable else available_before(web, repo, module, version)
        if older:
            return row(WARN, t["candidate"].format(v=version, p=older), repo_url(repo), module_url(repo, older, module))
        unreachable = unreachable or unknown
        branch = branch_status(web, repo, version)
        if branch in ("no_repo", "no_branch"):
            return row(FAIL, t[branch].format(v=version), repo_url(repo) if branch == "no_branch" else None)
        if branch is None or unreachable:
            return row(UNKNOWN, t["unknown"])
    if package:
        return row(FAIL, t["not_migrated"].format(v=version, l=latest), repo_url(repo, version) if repo else None)
    return row(FAIL, t["nowhere"].format(r=shown if repo else "OCA", v=version))


def extract(text):
    """OCA repositories and their modules mentioned in a text, in order of appearance."""
    items = []
    for line in text.splitlines():
        line = GITHUB_OCA_URL.sub(lambda m: f" OCA/{m.group(1)}" + (f"/{m.group(2)}" if m.group(2) else "") + " ", line)
        found = list(REPO_IN_TEXT.finditer(line))
        for index, match in enumerate(found):
            repo, module = match.group(1).rstrip(".-_"), match.group(2)
            if module:
                items.append((repo, module))
                continue
            # Modules belong to the nearest repository on the line: the text up to the next OCA/ mention.
            end = found[index + 1].start() if index + 1 < len(found) else len(line)
            rest = line[match.end():end]
            modules = TICKED.findall(rest)
            listed = LISTED.match(rest)
            if not modules and listed:
                modules = [m.strip() for m in listed.group(1).split(",") if MODULE.match(m.strip()) and "_" in m.strip()]
            items.extend([(repo, m) for m in modules] or [(repo, None)])
    unique = [item for item in dict.fromkeys(items) if REPO.match(item[0])]
    # A repository named alone and also with modules is checked through its modules.
    with_modules = {repo for repo, module in unique if module}
    return [item for item in unique if item[1] or item[0] not in with_modules]


def parse_item(value):
    parts = value.strip().strip("`").split("/")
    if parts and parts[0] == "OCA":
        parts = parts[1:]
    if not 1 <= len(parts) <= 2 or not REPO.match(parts[0]) or (len(parts) == 2 and not MODULE.match(parts[1])):
        raise ValueError(f"invalid item {value!r}: use OCA/<repository> or OCA/<repository>/<module>")
    return parts[0], (parts[1] if len(parts) == 2 else None)


def report(rows, version, skipped, lang="en"):
    t = TEXT[lang]
    lines = [t["header"].format(v=version), "|---|---|---|"]
    for repo, module, mark, note, links in rows:
        repo_cell = f"[{repo}]({links['repo']})" if links.get("repo") else repo
        module_cell = f"`{module}`" if module else "—"
        if module and links.get("module"):
            module_cell = f"[{module_cell}]({links['module']})"
        lines.append(f"| {repo_cell} | {module_cell} | {mark} {note} |")
    if skipped:
        lines += ["", t["more"].format(n=skipped, m=MAX_ITEMS)]
    counts = {mark: sum(1 for row in rows if row[2] == mark) for mark in (OK, WARN, FAIL, UNKNOWN)}
    lines += ["", f"OCA_CHECK: {len(rows)} checked, {counts[OK]} ok, {counts[WARN]} to migrate, "
                  f"{counts[FAIL]} wrong, {counts[UNKNOWN]} unverified"]
    return "\n".join(lines)


def run(items, version, web, lang="en"):
    items = list(dict.fromkeys(items))
    if not items:
        return TEXT[lang]["none"] + "\nOCA_CHECK: 0 checked"
    checked = items[:MAX_ITEMS]
    with ThreadPoolExecutor(max_workers=8) as pool:
        rows = list(pool.map(lambda item: check(web, item[0], item[1], version, lang), checked))
    web.save()
    return report(rows, version, len(items) - len(checked), lang)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True, help="Odoo version, e.g. 19 or 19.0")
    parser.add_argument("--text-file", help="find the OCA repositories and modules in this text")
    parser.add_argument("--cache", default=str(Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
                                               / "odoo-oca-developer" / "oca-check.json"))
    parser.add_argument("--lang", choices=sorted(TEXT), default="en", help="language of the table")
    parser.add_argument("items", nargs="*", help="OCA/<repository> or OCA/<repository>/<module>")
    args = parser.parse_args(argv)
    match = VERSION.match(args.version.strip())
    if not match:
        print("ERROR: the version must be a major Odoo version such as 19 or 19.0.", file=sys.stderr)
        return 2
    try:
        items = [parse_item(value) for value in args.items]
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    if args.text_file:
        items += extract(Path(args.text_file).read_text(encoding="utf-8", errors="replace"))
    print(run(items, f"{match.group(1)}.0", Web(args.cache), args.lang))
    return 0


if __name__ == "__main__":
    sys.exit(main())
