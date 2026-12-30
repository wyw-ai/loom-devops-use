"""Fetch for a server installation, independently of an interactive login.

An operator, never an action argument, chooses the pre-bound read-only service.
Keep this code in the independent host so a Manager cannot update its own grant.
"""
import ast
import hashlib
import io
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from providers import github, github_access, server_recipes
from sdk.contract import Refusal, label, loads, require

DEVOPS = "wyw-ai/loom-devops-use"
MAX = 128 << 20


def _checksum(data):
    return hashlib.sha256(data).hexdigest()


def manager_zip(root):
    """Apply the repository's declarative packaging list without executing its Python."""
    recipe = root / "release.py"
    require(recipe.is_file() and recipe.stat().st_size < 128 * 1024, "unsupported_build_recipe")
    try:
        tree = ast.parse(recipe.read_bytes())
        build, = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build"]
        node, = [n for n in build.body if isinstance(n, ast.Assign) and len(n.targets) == 1
                 and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "names"]
        names = ast.literal_eval(node.value)
    except (ValueError, TypeError, RecursionError, SyntaxError):
        raise Refusal("unsupported_build_recipe") from None
    require(isinstance(names, list) and 0 < len(names) < 1024
            and all(isinstance(n, str) and re.fullmatch("[a-zA-Z0-9_./-]+", n)
                    and all(p not in ("", ".", "..") for p in n.split("/")) for n in names)
            and len(set(names)) == len(names), "invalid_package")
    buf = io.BytesIO()
    with ZipFile(buf, "w") as package:
        for name in sorted(names):
            path = root / name
            require(path.resolve() == path and path.is_file(), "invalid_package")
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            data = path.read_bytes()
            if path.suffix in (".py", ".txt", ".json", ".yaml", ".html", ".css", ".js", ".svg", ".md"):
                data = data.replace(b"\r\n", b"\n")
            if path.suffix == ".py":
                compile(data, name, "exec")
            package.writestr(info, data)
    from host.main import validate_archive
    body = buf.getvalue()
    validate_archive(body)
    return body


def build_from_tree(root, slug, commit, artifact, *, core=None):
    """Build exactly one registered official target, never run repository scripts."""
    dependencies = {}
    if (slug, artifact) == (DEVOPS, "manager.zip"):
        data = manager_zip(root)
    else:
        require((slug, artifact) in server_recipes.RELEASE_MANIFESTS and core is not None,
                "unsupported_build_recipe")
        dependencies["loom-core"] = server_recipes.CORE
        with TemporaryDirectory() as work:
            data = server_recipes.build(root, slug, commit, core, Path(work), artifact=artifact)
    return dict(schema=1, repository="https://github.com/" + slug, commit=commit, artifact=artifact,
                platform="linux/amd64", dependencies=dependencies, sha256=_checksum(data), size=len(data)), data


def resolve(cfg, *, db=None):
    slug = github.canonical(cfg["repository"]).removeprefix("https://github.com/")
    require(cfg["repository"] == "https://github.com/" + slug and cfg["ref"] == "main"
            and not cfg.get("inbox"), "wrong_artifact")
    service = label(cfg["github_service"])
    if "site_actor" in cfg:
        from providers import github_app, github_managed
        # Only a host-approved feed can opt in. Never infer a principal from
        # the caller, or pass a site credential to the source build path.
        require(db is not None and service == "site-installation"
                and cfg.get("build_provider") == "github_actions", "github_configuration")
        actor = label(cfg["site_actor"])
        scope = github_managed.read_scope(db, db.site(), actor)
        require(scope is not None, "github_access_denied")
        bound = github_app.reader(actor, slug, scope=scope)
    else:
        bound = github_access.binding(service, service=True)
    require(bound and github_access.metadata(bound, "status", {}).get("mode") == "installation",
            "github_service_authorization_required")
    info = github_access.metadata(bound, "resolve", dict(repository=slug, ref="main"))
    commit = github._commit(info.get("commit"))
    require(cfg.get("pin", commit) == commit, "github_revision_changed")
    return bound, slug, commit


def artifact(cfg, *, db=None):
    """The only non-interactive pull path. Never retry using a personal identity."""
    bound, slug, commit = resolve(cfg, db=db)
    target = label(cfg["artifact"])
    selected = cfg.get("build_provider", "devops")
    if selected == "devops":
        with TemporaryDirectory() as work:
            root = Path(work) / "source"
            github.fetch(cfg["repository"], root, revision=commit, service=cfg["github_service"])
            core = None
            if slug != DEVOPS:
                core = Path(work) / "core"
                github.fetch("https://github.com/wyw-ai/loom-core", core,
                             revision=server_recipes.CORE, service=cfg["github_service"])
            return build_from_tree(root, slug, commit, target, core=core)
    require(selected == "github_actions", "invalid_build_provider")
    return released(bound, slug, commit, target)


def released(bound, slug, commit, target):
    def get(name, cap):
        return github_access.invoke(bound, "release_asset",
                                    dict(repository=slug, commit=commit, artifact=name), limit=cap)[0]
    try:
        proof = loads(get(server_recipes.release_manifest(slug, target), 8192))
        require(isinstance(proof, dict) and proof["repository"] == "https://github.com/" + slug
                and proof["commit"] == commit and proof["artifact"] == target
                and proof["platform"] == "linux/amd64" and proof["schema"] == 1
                and type(proof["size"]) is int and 0 < proof["size"] <= MAX
                and type(proof["dependencies"]) is dict and len(proof["dependencies"]) <= 20
                and all(re.fullmatch("[a-zA-Z0-9_.-]{1,64}", k) and re.fullmatch("[0-9a-f]{40}", v)
                        for k,v in proof["dependencies"].items()), "wrong_artifact")
        data = get(target, proof["size"])
        require(_checksum(data) == proof["sha256"] and len(data) == proof["size"], "bad_delivery")
        return {k: proof[k] for k in ("repository","commit","artifact","platform","schema",
                                      "dependencies","size","sha256")}, data
    except (ValueError, KeyError, TypeError):
        raise Refusal("bad_delivery") from None
