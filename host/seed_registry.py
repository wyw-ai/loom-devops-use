"""Bind the standard OI seed's local Registry without taking over arbitrary sites."""
from pathlib import Path
from types import SimpleNamespace

from manager.plan import deployment_ref
from manager.state import now
from providers import local_oic, oic
from providers.runtime import resolve
from sdk.contract import digest, loads, require
from sdk.manifest import snapshot
from start import save


def lane_for(state, realm):
    lane = state / "services/registry-lane"
    if not lane.exists():
        return None
    require(lane.resolve() == lane and all(
        (lane / f).is_file() and not (lane / f).is_symlink()
        for f in ("issued.json", "connection.json", "publish.key", "server.pem")
    ), "registry_incomplete")
    issued = loads((lane / "issued.json").read_bytes())
    require(issued.get("version") == 1 and issued["realm"] == realm, "registry_identity_changed")
    return lane


def registry_settings(home, realm):
    config = dict(source="local", state_dir=str(home / "index"))
    lane = lane_for(home.parent.parent, realm)
    if lane:
        row = loads((lane / "connection.json").read_bytes())
        ref = oic.instance_ref("server", "server", "registry", "registry")
        require(row["instance_ref"] == ref and row["publisher"] == "local"
                and row["channel"] == "server" and row["origin"] == "http://127.0.0.1:18851",
                "registry_identity_changed")
        config.update(artifact_origins=[row["origin"]],
                      publishers={"consumer:" + ref + ":LOOM_REGISTRY_PUBLISH": row["publisher"]})
    return config


def upgrade_reader(conf, revision):
    """One-time CAS for an OIC worker whose original seed receipt we own.

    Only the two new settings are patched. A retry after an interrupted update
    can recognise the exact revision computed by OIC, never an arbitrary edit.
    """
    local, settings = conf["local"], conf["config"]
    slot = local_oic.fingerprint([local["config"], local["host"], local["channel"], "registry"])
    marker = Path(local["state_dir"]) / (slot + ".json")
    if not marker.exists():
        return  # The regular OIC driver handles initial install and conflicts.
    require(marker.resolve() == marker, "invalid_path")
    receipt = loads(marker.read_bytes())
    def binding(values):
        return local_oic.fingerprint([local.get("user"), "registry", values])
    if receipt["binding"] == binding(settings):
        return
    before = dict(source="local", state_dir=settings["state_dir"])
    require(receipt["binding"] == binding(before) and receipt.get("revision")
            and len(receipt["packages"]) == 1 and receipt["packages"][0]["digest"] == revision,
            "unexpected_instance")
    require(snapshot(Path(conf["releases"][revision]).parent) == revision, "artifact_changed")
    original = dict(conf, config=before)
    def current():
        return local_oic._cli(local, "app", "inspect", "registry")

    row = current()
    require(row and row.get("owner") == "local" and row["package"] == row["instance_id"] == "registry"
            and {"publish_package", "publish_bundle"} <= set(row["exports"]["actions"]),
            "unexpected_instance")
    if row["revision"] == receipt["revision"]:
        local_oic.reconcile(original, "stop", "registry", revision)
        receipt = loads(marker.read_bytes())
        row = current()
    require(not row["autostart"] and not row["ready"], "unexpected_instance")
    expected = local_oic._transition_revision(row, settings, receipt["revision"])
    if row["revision"] != expected:
        require(row["revision"] == receipt["revision"], "unexpected_instance")
        try:
            local_oic._cli(local, "app", "configure", "registry", "--revision", receipt["revision"],
                           settings={k:v for k,v in settings.items() if k not in before})
        except Exception:
            if current()["revision"] == receipt["revision"]:
                local_oic.reconcile(original, "start", "registry", revision)
            raise
    require(current()["revision"] == expected, "unexpected_instance")
    local_oic._save(marker, dict(receipt, binding=binding(settings), revision=expected))


def before_upgrade(root, site, runtime, configure):
    """Recreate the original managed site before extending any authority.

    The Compose image carries the primary binaries and its DevOps implementation.
    Update only those identities. User sources, bindings and authorizations must
    still match the registered standard profile exactly.
    """
    identities = {}
    for app, current in runtime.ids.items():
        source = site["sources"]["standard-" + app]
        item = source["revisions"][source["current"]]
        folder = Path(item["path"])
        require(folder.parent == root / "packages" / app and folder.resolve() == folder
                and snapshot(folder) == item["digest"], "seed_source_changed")
        old = loads((folder / "artifact.json").read_bytes())
        require(folder.name == digest(old) and set(old) == set(current)
                and all(old[k] == v for k,v in current.items() if k not in ("sha256", "binding")),
                "seed_identity_changed")
        identities[app] = old
    missing = site.get("standard_oi", {}).get("unavailable", {})
    recipes = SimpleNamespace(missing=missing,
        packages={k:v for k,v in runtime.recipes.packages.items() if k not in missing})
    require(not runtime.recipes.missing.keys() - missing.keys(), "standard_site_changed")
    expected = configure(root, runtime.cfg, runtime.realm, identities, recipes)
    if "distributions" in site:
        from host import registry_service
        registry_service.configure(expected, runtime.registry, profiles=False)
    require(expected == site, "standard_site_changed")
    return identities


def migrate_site(db, runtime, site, previous, configure, registration):
    """One journal transition followed by two recoverable profile replacements."""
    root = runtime.root
    original = root / "registry-upgrade.json"
    if original.exists():
        receipt = loads(original.read_bytes())
        require(receipt["site_id"] == str(db.site_id) and receipt["target"] == digest(site)
                and previous in (receipt["before"], site)
                and loads((root / "registered.json").read_bytes()) in
                    (registration(receipt["before"]), registration(site)), "seed_upgrade_changed")
        previous = receipt["before"]
    else:
        require("distributions" in site and previous.get("distributions") != site["distributions"],
                "unexpected_registry")
        require(loads((root / "registered.json").read_bytes()) == registration(previous),
                "unverified_seed")
    old = before_upgrade(root, previous, runtime, configure)
    if not original.exists():
        save(original, dict(site_id=str(db.site_id), target=digest(site), before=previous))
    stamp = digest([previous,site])
    with db.atomic():
        require(not db.pending() and not db.store_pending(), "site_busy")
        if db.get("migration", stamp, False) is None:
            for app, identity in old.items():
                if identity == runtime.ids[app]:
                    continue
                key = deployment_ref("local", app)
                dep = db.get("deployment", key, False)
                if not dep:
                    continue
                require(dep["project"] == app and dep["state"] == "running", "unexpected_deployment")
                source = "standard-" + app
                prior = db.get("release", dep["release_id"])
                model = db.get("project", app)
                require(model["source"] == prior["source"] == source
                        and prior["revision"] == previous["sources"][source]["current"]
                        and prior["digest"] == previous["sources"][source]["revisions"][prior["revision"]]["digest"]
                        and list(prior["artifacts"].values()) == [digest(identity)], "release_changed")
                candidate = resolve(site, model, site["sources"][source]["current"])
                require(candidate["spec"] == prior["spec"], "unsupported_seed_upgrade")
                candidate["artifacts"] = {next(iter(prior["artifacts"])):digest(runtime.ids[app])}
                rid = "rel-" + digest(candidate)[:32]
                require(not db.get("release", rid, False), "release_conflict")
                db.put("release", rid, dict(candidate, release_id=rid, created=now()))
                dep.update(previous=dep["release_id"], release_id=rid, revision=dep["revision"]+1,
                           version=candidate["revision"], health="unknown")
                dep["versions"][rid] = dep["bindings"]
                db.put("deployment", key, dep)
            db.put("migration", stamp, dict(at=now(), before=digest(previous), after=digest(site)))
    save(root / "site.json", site)
    save(root / "registered.json", registration(site))
    # Preserve the original pre-Registry recovery record when adding profiles.
    backup = root / "before-registry.json"
    if backup.exists():
        backup = root / "before-registry-profiles.json"
    original.replace(backup)
