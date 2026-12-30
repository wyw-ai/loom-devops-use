"""Site-owned candidate importer. Called over a local socket by both Managers.

Source locations, templates and publication authorities are operator configuration.
Importing a verified snapshot never changes the running deployment.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import tempfile
import time

from host import catalog, main, package_feed, remote_feeds
from manager.state import Store
from sdk.contract import Refusal, digest, label, require
from sdk.manifest import inside, snapshot, sha
from start import lock, save


def checked_dir(name):
    p=Path(name)
    require(p.is_absolute() and p.resolve()==p and p.is_dir(),"invalid_path")
    return p


def file_bytes(path, limit):
    require(path.resolve()==path and path.is_file() and path.stat().st_size<=limit,"invalid_artifact")
    with path.open("rb") as f:
        data=f.read(limit+1)
    require(len(data)<=limit,"invalid_artifact")
    return data


def delivery(root, config):
    candidates=[]
    for path in root.glob("*/receipt-*.json"):
        record=json.loads(file_bytes(path,8192))
        if (record.get("repository")!=config["repository"] or record.get("artifact")!=config["artifact"]
                or record.get("ref")!="refs/heads/"+config["ref"]):
            continue
        if config.get("pin") and config["pin"]!=record.get("commit"):
            continue
        seq=record.get("sequence")
        require(type(seq) is list and len(seq)==2 and all(type(n) is int and n>0 for n in seq)
                and record["platform"]=="linux/amd64" and str(record["run_id"])==path.parent.name,
                "invalid_delivery")
        candidates.append((seq,record,path.parent))
    require(candidates,"missing_delivery")
    seq,item,folder=max(candidates,key=lambda row:row[0])
    require(all(s!=seq or r==item for s,r,_ in candidates),"ambiguous_delivery")
    return item, folder


def identity(cfg):
    return {k:cfg[k] for k in ("kind","label","location","repository","ref","artifact") if k in cfg}


def verified_asset(item, data):
    require(re.fullmatch("[a-f0-9]{40}",item["commit"]) and item["schema"]==1
            and item["platform"]=="linux/amd64" and item["size"]==len(data)
            and hashlib.sha256(data).hexdigest()==item["sha256"],"bad_delivery")


def artifact(cfg, *, db=None):
    require("site_actor" not in cfg or "github_service" in cfg, "github_configuration")
    if "github_service" in cfg:
        from host import github_source
        require(cfg["kind"]=="github_release" and "inbox" not in cfg, "wrong_artifact")
        item,data=github_source.artifact(cfg, db=db)
    elif (cfg["kind"]=="github_release" and not cfg.get("inbox")) or cfg.get("transport")=="github_release":
        item,data=remote_feeds.artifact(cfg)
    elif cfg["kind"]=="github_release":
        folder=checked_dir(cfg["inbox"])
        item,p=delivery(folder,cfg)
        require(re.fullmatch("[a-f0-9]{64}",item["sha256"]),"invalid_artifact")
        data=file_bytes(p/item["sha256"],128<<20)
    else:
        folder=checked_dir(cfg["inbox"])
        item=json.loads(file_bytes(folder/"source.json",8192))
        require(item["repository"]==cfg["repository"] and item["artifact"]==label(cfg["artifact"]),
                "wrong_artifact")
        data=file_bytes(folder/cfg["artifact"],128<<20)
    verified_asset(item,data)
    origin=dict(identity(cfg),verified=True,**{k:item[k] for k in
                ("commit","platform","run_id","dependencies","sha256") if k in item})
    prefix = "ci-"
    if "github_service" in cfg:
        origin["build_provider"] = cfg.get("build_provider", "devops")
        prefix = "build-" if origin["build_provider"] == "devops" else "actions-"
    return prefix+item["commit"][:12]+"-"+item["sha256"][:10], origin, data, item.get("sequence")


def copy(root, source, *, replacement=None):
    # Local workspace trees can change. Publish only one verified immutable snapshot.
    prior=snapshot(source)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        tree=Path(temp)/"source"
        shutil.copytree(source,tree,symlinks=True)
        require(prior==snapshot(tree)==snapshot(source),"source_changed")
        if replacement:
            expected,relative,data=replacement
            require(prior==expected,"template_changed")
            target=inside(tree,relative)
            require(target.is_file(),"missing_artifact")
            target.write_bytes(data)
        fingerprint=snapshot(tree)
        dst=root/fingerprint
        if not dst.exists():
            tree.rename(dst)
        require(dst.resolve()==dst and snapshot(dst)==fingerprint,"source_changed")
        return dict(path=str(dst),digest=fingerprint)


def snapshot_candidate(home, config, src, *, db=None):
    require("runtime_layer" not in config or config.get("layout") == "oiapp"
            and config["kind"] == "github_release", "invalid_runtime_layer")
    root=home/"updates"
    root.mkdir(exist_ok=True,mode=0o700)
    checked_dir(root)
    if config["kind"]=="workspace":
        folder=checked_dir(config["workspace"])
        relative=config.get("relative",".")
        path=checked_dir(folder/relative)
        require(path.is_relative_to(folder) and not root.is_relative_to(path),"invalid_path")
        desc=copy(root,path)
        current=src.get("current")
        record=src["revisions"].get(current)
        if record and record["digest"]==desc["digest"] and record.get("origin",{}).get("verified") and record["origin"].get("kind")=="workspace":
            return current,record
        proof=dict(identity(config),verified=True,sha256=desc["digest"])
        return "ws-"+desc["digest"][:20],dict(desc,origin=proof)
    version,proof,body,sequence=artifact(config, db=db)
    if config.get("layout") in ("tree", "oiapp"):
        require(config["kind"] == "github_release" and config["ref"] == "main"
                and not config.get("manager"), "wrong_artifact")
        desc = package_feed.prepare(root, config, src, body)
        if "runtime_layer" in config:
            # An operator can re-pin dependencies without changing the CI archive.
            # Keep the publisher's proof intact and distinguish composite snapshots.
            version = label(version + "-rt-" + desc["digest"][:20])
    elif config.get("manager"):
        require(config["artifact"]=="manager.zip" and
                src["project"] in ("devops-manager","devops"),"wrong_artifact")
        def install(base, rev, value):
            require(value==proof["sha256"] and rev==version,"wrong_artifact")
        main.stage(home,version,proof["sha256"],body,install=install)
        desc=catalog._source_tree(home,proof["sha256"],src["project"])
    else:
        template=src["revisions"][config["template"]]
        dest=config["replace"]
        require(Path(dest).name==config["artifact"],"wrong_artifact")
        desc=copy(root,checked_dir(template["path"]),replacement=(template["digest"],dest,body))
    desc["origin"]=proof
    if sequence:
        desc["sequence"]=sequence
    return version,desc


def sync(db,home,key,expected):
    label(key)
    checked_dir(home)
    base=db.base_site()
    src=base["sources"][key]
    require(digest(src)==expected,"source_changed")
    config=src["upstream"]
    if config["kind"]=="image":
        version,desc=remote_feeds.image(config,src,base.get("pins",{}))
    else:
        version,desc=snapshot_candidate(home,config,src,db=db)
    with db.atomic(),lock(home/".catalog.lock"):
        current=db.base_site()
        source=current["sources"][key]
        require(digest(source)==expected and not db.pending(),"busy")
        if "site_actor" in config:
            from providers import github_managed
            require(github_managed.read_scope(db, db.site(), label(config["site_actor"])) is not None,
                    "github_access_denied")
        revisions=source["revisions"]
        require(version not in source.get("retired",[]), "version_conflict")
        prior = revisions.get(version)
        if prior is not None and prior != desc:
            # A rerun of the same trusted build may get a newer run or attempt.
            # Preserve the origin of existing Releases and advance the receipt watermark only.
            def content(row):
                return {**row, "sequence": None,
                        "origin": {**row.get("origin", {}), "run_id": None}}
            require(desc.get("sequence") and prior.get("sequence")
                    and prior["sequence"] < desc["sequence"] and content(prior) == content(desc),
                    "version_conflict")
        previous=revisions.get(source.get("current"),{})
        if (previous.get("sequence") and desc.get("sequence") and previous!=desc
                and previous["origin"]["ref"]==desc["origin"]["ref"]):
            require(previous["sequence"]<desc["sequence"],"older_delivery")
        bound = package_feed.bind(current, key, config, desc)
        if bound or source.get("current")!=version or prior!=desc:
            revisions[version]=desc
            source["current"]=version
            save(db.path/"site.json",current)
    return version


def _build(site, home, key, expected):
    # The worker owns its PG connection, and sync re-checks the config under lock
    # before publishing. A restart loses only the in-flight read, never a release.
    with closing(Store(site)) as db:
        revision = sync(db, home, key, expected)
        return revision, digest(db.base_site()["sources"][key])


class Imports:
    """One in-flight build per source, shared by both Managers on the host.

    The UnixStreamServer dispatches requests serially. Only the executor does
    slow work. A pending request is polled with the same check_updates action.
    """
    def __init__(self, pool, site, home):
        self.pool, self.site, self.home = pool, site, home
        self.jobs = {}

    def check(self, db, key, expected, budget=0.25):
        src = db.base_site()["sources"][label(key)]
        require(digest(src) == expected, "source_changed")
        if "github_service" not in src["upstream"]:
            return sync(db, self.home, key, expected)
        # Expire an uncollected result even if this is the first request to
        # revisit its own key. A new check must not attest yesterday's HEAD.
        for old, (_, task, stamp) in list(self.jobs.items()):
            if task.done() and stamp and time.monotonic() - stamp[0] > 60:
                self.jobs.pop(old)
        if key not in self.jobs:
            require(len(self.jobs) < 128, "busy")
            job = self.pool.submit(_build, self.site, self.home, key, expected)
            finished = []
            job.add_done_callback(lambda _: finished.append(time.monotonic()))
            self.jobs[key] = expected, job, finished
        initial, job, _ = self.jobs[key]
        done, _ = wait([job], timeout=budget)
        require(done, "github_build_pending")
        self.jobs.pop(key)
        revision, final = job.result()
        latest = db.base_site()["sources"][key]
        require(expected in (initial, final) and digest(latest) == final
                and latest["current"] == revision, "source_changed")
        return revision


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(18)
        try:
            args=json.loads(self.rfile.readline(1024))
            with closing(Store(self.server.site)) as db:
                rev=self.server.imports.check(db,args["source"],args["expected"])
            outcome=dict(ok=True,revision=rev)
        except Exception as error:
            outcome=dict(ok=False,code=error.code if isinstance(error,Refusal) else "source_unavailable")
            print("candidate sync refused",outcome["code"],flush=True)
        self.wfile.write(json.dumps(outcome).encode()+b"\n")


def serve(server, site, home):
    """Both socket activation and the native host use the same import queue."""
    server.site = checked_dir(site)
    server.home = checked_dir(home)
    with ThreadPoolExecutor(max_workers=1) as pool:
        server.imports = Imports(pool, server.site, server.home)
        server.serve_forever()


def run():
    parser=argparse.ArgumentParser()
    parser.add_argument("--site",type=Path,required=True)
    parser.add_argument("--home",type=Path,required=True)
    args=parser.parse_args()
    require(os.environ.get("LISTEN_FDS")=="1" and os.environ.get("LISTEN_PID")==str(os.getpid()),"socket_required")
    with socketserver.UnixStreamServer("",Handler,bind_and_activate=False) as server:
        server.socket.close()
        server.socket=socket.socket(fileno=3)
        serve(server, args.site, args.home)


if __name__=="__main__":
    run()
