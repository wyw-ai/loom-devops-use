"""Local Registry publisher. Only the site service can write the artifact index.

Run under the catalog account with a manager-only systemd socket. Plans only
materialize ZIPs in the private spool. No OIC device endpoints are used.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import sys
import tempfile
import threading
import time

if __package__:
    from . import publish, distribution, candidates
else:
    import publish, distribution, candidates


def encode(data):
    return json.dumps(data,sort_keys=True,separators=(",",":")).encode()


def digest(data):
    return hashlib.sha256(encode(data)).hexdigest()


def save(path,data):
    with publish.atomic(path) as f:
        f.write(encode(data))


def version(row):
    return tuple(map(int,row["manifest"]["version"].split(".")))


def coordinate(row):
    m = row["manifest"]
    return row["kind"], m["name"], m["platform"], m["arch"]


def check(value, code="invalid_candidate"):
    if not value:
        raise ValueError(code)


def current(entries):
    result = {}
    for e in entries:
        key = coordinate(e)
        old = result.get(key)
        if not old or version(old)<version(e):
            result[key] = e
        elif version(old)==version(e):
            check(old["sha256"]==e["sha256"],"immutable_conflict")
    return result


class Publisher:
    def __init__(self,policy):
        self.policy = policy
        self.art = Path(policy["directory"])
        self.spool = Path(policy["spool"])
        self.inbox = self.spool/"candidates"
        self.work = self.spool/"distribution"
        self.work.mkdir(mode=0o700,exist_ok=True)
        self.mutex = threading.Lock()
        self.serial = threading.Lock()

    def public(self,row):
        m = row["manifest"]
        rule = self.policy["repositories"][row["repo"]]
        data = dict(application=m["name"],kind=row["kind"],version=m["version"],
                    publisher=m["publisher"],platform=m["platform"],arch=m["arch"],
                    sha256=row["sha256"],repository="https://github.com/"+rule["repository"],
                    commit=row["commit"])
        if row["kind"]=="bundle":
            data["packages"] = m["packages"]
        for key in ("run_id","builder","builder_repository","derived_from","trigger_sha256"):
            if key in row:
                data[key] = row[key]
        return data

    def released(self):
        rows = {}
        for row, channels in candidates.published(self.policy):
            rule = self.policy["repositories"].get(row.get("repo"))
            if rule and rule["channels"] == channels:
                rows[row["sha256"]] = row
        return rows

    def inventory(self):
        released = self.released()
        active = current(released.values())
        pending = []
        for p in self.inbox.glob("*.json"):
            row = json.loads(p.read_bytes())
            if candidates.managed(self.policy,row):
                publish.checked(row,self.policy)
                pending.append(row)
        newest = current(pending)
        bundles = [r for r in active.values() if r["kind"]=="bundle"]
        groups,items,offers = {},[],{}
        staged = {}
        for key in sorted(set(active)|set(newest)):
            kind,name,platform,arch = key
            old,nxt = active.get(key),newest.get(key)
            item = self.public(old or nxt)
            if not old:
                for k in ("version","sha256","commit","packages"):
                    item.pop(k,None)
            related = []
            if kind=="app":
                for b in bundles:
                    m = b["manifest"]
                    if (m["platform"],m["arch"])==(platform,arch) and (
                            item["publisher"],name) in distribution.dependencies(b):
                        related.append(b)
            item["dependents"] = sorted(b["manifest"]["name"] for b in related)
            if old and nxt and version(nxt)==version(old) and candidates.conflicts(old,nxt):
                # Quarantine an already staged collision without hiding other updates.
                item["code"] = "immutable_conflict"
            elif nxt and (not old or version(nxt)>version(old)):
                item["candidate"] = self.public(nxt)
                staged[nxt["sha256"]] = item
                m=nxt["manifest"]
                group=kind,name,m["version"],nxt["repo"],nxt["commit"]
                groups.setdefault(group,[]).append((nxt,old,related))
            items.append(item)
        for (kind,name,ver,repo,commit),members in groups.items():
            platforms = sorted(r["manifest"]["platform"] for r,_,_ in members)
            required = self.policy["repositories"][repo].get("required_platforms",{}).get(kind+"/"+name,[])
            missing = sorted(set(required).difference(platforms))
            if missing:
                for r,_,_ in members:
                    staged[r["sha256"]]["missing_platforms"] = missing
                continue
            deps = sorted({b["manifest"]["name"] for _,_,others in members for b in others})
            key = digest([[r["sha256"],old and old["sha256"],sorted(x["sha256"] for x in others)]
                          for r,old,others in members])
            offer = dict(key=key,application=name,kind=kind,version=ver,platforms=platforms,
                         commit=commit,repository=self.public(members[0][0])["repository"],dependents=deps)
            offers[key] = offer,members
        return dict(items=items,choices=[v[0] for v in offers.values()]),offers,released

    def plan(self,key):
        _,offers,released = self.inventory()
        check(key in offers,"stale_option")
        offer,members = offers[key]
        active = current(released.values())
        # Leave room for independent member updates sharing a CI version.
        numbers = [version(b) for _,_,others in members for b in others]
        next_ver = offer["version"]
        if numbers and max(numbers)>=version(members[0][0]):
            a,b,c = max(numbers)
            next_ver = f"{a}.{b}.{c+1}"
        # An independent CI build may already own that Bundle coordinate.
        # Reserve one common, unused version for every platform in this plan.
        related_ids = {coordinate(b) for _,_,others in members for b in others}
        if related_ids:
            reserved = set()
            for path in self.inbox.glob("*.json"):
                row = json.loads(path.read_bytes())
                if coordinate(row) in related_ids:
                    reserved.add(version(row))
            a,b,c = map(int,next_ver.split("."))
            while (a,b,c) in reserved:
                c += 1
                next_ver = f"{a}.{b}.{c}"
        package = []
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            for row,old,related in members:
                archive = self.inbox/(row["sha256"]+".zip")
                publish.verify(archive,row)
                if row["kind"]=="bundle":
                    check(all(pin["sha256"] in released for pin in row["manifest"]["packages"]),
                          "unpublished_dependency")
                    distribution.verify(row,archive,self.art)
                package.append((row,archive))
                if row["kind"]=="app":
                    derived=distribution.assemble(Path(tmp),row,archive,related,self.art,next_ver)
                    for bundle,path in derived:
                        check(candidates.managed(self.policy,bundle),"unmanaged_dependency")
                        for field in ("run_id","builder","builder_repository"):
                            if field in row:
                                bundle[field]=row[field]
                        package.append((bundle,path))
            entries,items = [],[]
            for r,path in sorted(package,key=lambda pair:pair[0]["kind"]):
                publish.checked(r,self.policy)
                prev = active.get(coordinate(r))
                check(not prev or version(prev)<version(r),"stale_option")
                entries.append(r)
                items.append(dict(self.public(r),previous=prev and prev["manifest"]["version"],status="pending"))
                target=self.work/(r["sha256"]+".zip")
                if not target.exists():
                    try:
                        os.link(path,target)
                    except FileExistsError:
                        pass
                publish.verify(target,r)
        fingerprint = digest([entries,self.policy])
        summary = dict(offer,items=items,fingerprint=fingerprint)
        save(self.work/(fingerprint+".json"),dict(summary=summary,entries=entries))
        return summary

    def _commit(self,job):
        import fcntl
        data = job["plan"]
        items = job["items"]
        entries = data["entries"]
        # Serialize with standalone publishers. Expose the batch to OIS only
        # after every Registry receipt matches its pinned coordinates and SHA.
        with (self.art/".publish.lock").open("a") as lock:
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX)
            _,offers,released=self.inventory()
            if all(r["sha256"] in released for r in entries):
                for i in items:
                    i["status"]="succeeded"
                return
            check(digest([entries,self.policy])==job["fingerprint"],"stale_plan")
            candidates.check_available(self.policy,entries)
            check(job["key"] in offers,"stale_plan")
            for r in entries:
                meta = candidates.metadata(self.inbox,r)
                if meta.exists():
                    check(not candidates.conflicts(json.loads(meta.read_bytes()),r),"immutable_conflict")
            acl=self.art/"access.json"
            access=json.loads(acl.read_bytes()) if acl.exists() else {}
            for r in entries:
                rule=publish.checked(r,self.policy)
                sha=r["sha256"]
                check(access.get(sha,rule["channels"])==rule["channels"])
                src=self.work/(sha+".zip")
                dest=self.art/(sha+".zip")
                publish.verify(src,r)
                if not dest.exists():
                    with publish.atomic(dest) as f,src.open("rb") as stream:
                        shutil.copyfileobj(stream,f,1<<20)
                publish.verify(dest,r)
                access[sha]=rule["channels"]
            for r in entries:
                distribution.verify(r,self.art/(r["sha256"]+".zip"),self.art)
            for item,r in zip(items,entries):
                publish.submit(self.policy,r)
                item["status"]="acknowledged"
                self.checkpoint(job)
            for r in entries:
                save(self.art/(r["sha256"]+".json"),r)
            save(acl,access)
            for i in items:
                i["status"]="succeeded"

    def checkpoint(self,job):
        save(self.work/(job["operation_id"]+".json"),job)

    def execute(self,job):
        with self.serial:
            try:
                job["status"]="running"
                self.checkpoint(job)
                self._commit(job)
                job["status"]="succeeded"
            except Exception as exc:
                job["status"]="failed"
                job["code"]=str(exc) if str(exc) in ("stale_plan","immutable_conflict") else "publication_failed"
                print(job["operation_id"],type(exc).__name__,job["code"],flush=True)
                for item in job["items"]:
                    if item["status"]=="pending":
                        item["status"]="failed"
            self.checkpoint(job)
            self.collect()

    def collect(self):
        # Remove only unused private materializations, never releases or receipts.
        cutoff = time.time()-86400
        keep=set()
        with self.mutex:
            for p in self.work.glob("*.json"):
                data=json.loads(p.read_bytes())
                if p.name.startswith("dist-op-"):
                    if data["status"] in ("queued","running"):
                        keep.update(e["sha256"] for e in data["plan"]["entries"])
                elif p.stat().st_mtime<cutoff:
                    p.unlink()
                else:
                    keep.update(e["sha256"] for e in data["entries"])
            for p in self.work.glob("*.zip"):
                if p.stem not in keep and re.fullmatch("[a-f0-9]{64}",p.stem):
                    p.unlink()

    def recover(self):
        for p in self.work.glob("dist-op-*.json"):
            job=json.loads(p.read_bytes())
            if job["status"] in ("queued","running"):
                threading.Thread(target=self.execute,args=(job,)).start()

    def request(self,msg):
        action=msg["action"]
        if action=="inventory":
            return self.inventory()[0]
        key,fp=msg["key"],msg.get("fingerprint")
        with self.mutex:
            if action=="plan":
                return self.plan(key)
            oid=msg["operation_id"]
            check(action in ("submit","status") and re.fullmatch("dist-op-[a-f0-9]{32}",oid)
                  and re.fullmatch("[a-f0-9]{64}",fp))
            path=self.work/(oid+".json")
            if path.exists():
                job=json.loads(path.read_bytes())
                check(job["fingerprint"]==fp and job["key"]==key)
            else:
                check(action=="submit","not_accepted")
                check(time.time()*1000 < msg["expires"],"plan_expired")
                data=json.loads((self.work/(fp+".json")).read_bytes())
                check(data["summary"]["key"]==key and data["summary"]["fingerprint"]==fp)
                job=dict(operation_id=oid,key=key,fingerprint=fp,plan=data,
                         status="queued",items=data["summary"]["items"])
                self.checkpoint(job)
                threading.Thread(target=self.execute,args=(job,)).start()
                return dict(status="queued",items=data["summary"]["items"])
            return {k:job[k] for k in ("status","items","code") if k in job}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        try:
            msg=json.loads(self.rfile.readline(8193))
            reply=dict(ok=True,result=self.server.publisher.request(msg))
        except Exception as exc:
            code=str(exc) if str(exc) in {"not_accepted","plan_expired","stale_plan","stale_option",
                                           "immutable_conflict","unpublished_dependency","unmanaged_dependency"} else "invalid_candidate"
            print("request refused",type(exc).__name__,code,flush=True)
            reply=dict(ok=False,error=code)
        self.wfile.write(encode(reply)+b"\n")


if __name__=="__main__":
    if os.getenv("LISTEN_PID")!=str(os.getpid()) or os.getenv("LISTEN_FDS")!="1":
        raise SystemExit("requires a single systemd Unix socket")
    with socketserver.ThreadingUnixStreamServer("",Handler,bind_and_activate=False) as server:
        server.socket.close()
        server.socket=socket.socket(fileno=3)
        server.publisher=Publisher(json.loads(Path(sys.argv[1]).read_bytes()))
        server.publisher.recover()
        server.serve_forever()
