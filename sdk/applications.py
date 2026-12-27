"""Compile one declared application to the existing release and executor contract."""
from copy import deepcopy

from sdk.contract import Refusal, fields, label, require
from sdk.manifest import order


def candidates(root, project):
    from sdk.discovery import discover
    try:
        return discover(root, project=project)
    except ValueError as error:
        raise Refusal("invalid_application_manifest", missing=[str(error)[:220]]) from None


def describe(row):
    doc = row["manifest"]
    return dict(application=row["project"], manifest=row["path"], inferred=row["inferred"],
                **(dict(build_targets=doc["build"]["targets"], build_only=not doc["units"])
                   if "build" in doc else {}),
                units=list(doc["units"]), services=[u["compose"]["service"] for u in doc["units"].values()
                                                   if "compose" in u],
                shares=sorted({d["share"] for d in doc.get("dependencies", {}).values() if "share" in d}),
                dependencies=sorted(doc.get("dependencies", {})),
                ports=[v["port"] for v in doc.get("endpoints", {}).values()],
                missing=sorted(set(row["missing"])))


def application_spec(root, path, project, delivery=None):
    row = next((r for r in candidates(root, project)
                if r["path"] == path and r["project"] == project), None)
    require(row and row["manifest"]["version"] == 2, "wrong_manifest")
    return compile_spec(row, delivery)


def compile_spec(row, delivery=None):
    doc = deepcopy(row["manifest"])
    declared = doc["units"]
    artifacts, units = {}, {}
    missing = set(row["missing"])
    if delivery is not None:
        # Only operator-approved sources can substitute their native packaging
        # for repository build details. They cannot drop dependency edges.
        fields(delivery, "units artifacts", "inputs")
        require(delivery["units"].keys() == declared.keys(), "delivery_unit_mismatch")
        missing = set(doc.get("inputs", [])) - set(delivery.get("inputs", []))
        artifacts = deepcopy(delivery["artifacts"])
    for name, unit in declared.items():
        common = {k: unit[k] for k in ("bindings", "requires", "ready") if k in unit}
        evidence = row["evidence"][name]
        if delivery is not None:
            target = delivery["units"][name]
            fields(target, "provider artifact")
            require(target["provider"] in ("native", "oic")
                    and target["artifact"] in artifacts
                    and artifacts[target["artifact"]]["kind"] ==
                    ("binary" if target["provider"] == "native" else "oiapp"), "invalid_delivery")
            units[name] = dict(target, **common)
            continue
        if "native" in unit or "oiapp" in unit:
            provider, kind = ("native", "binary") if "native" in unit else ("oic", "oiapp")
            artifacts[name] = dict(kind=kind, source="project")
        else:
            provider = "docker"
            if "dockerfile" in evidence:
                build = evidence["dockerfile"]
                artifacts[name] = dict(kind="image", source="project", build=build["context"],
                                       dockerfile=build["file"])
            elif "image" in evidence and ":" in evidence["image"].split("/")[-1]:
                image, version = evidence["image"].rsplit(":", 1)
                if version == "latest":
                    missing.add(name + ":image_version")
                artifacts[name] = dict(kind="image", source="registry", image=image, version=version)
            else:
                missing.add(name + ":pinned_image")
            # A restricted Docker slot must not silently discard Compose semantics.
            for setting in evidence.get("runtime_fields", []):
                if setting not in ("restart", "container_name"):
                    missing.add(name + ":compose:" + setting)
        units[name] = dict(common, provider=provider, artifact=name)
    doc.update(artifacts=artifacts, units=units)
    return dict(document=doc, templates={}, sequence=order(units), missing=sorted(missing),
                application=describe(row), declared=declared)
