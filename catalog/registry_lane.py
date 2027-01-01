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
        self.withdrawn = self.spool/"withdrawn.json"
        self.work.mkdir(mode=0o700,exist_ok=True)
        self.mutex = threading.Lock()
        self.serial = threading.Lock()

    def public(self,row):
        m = row["manifest"]
        rule = self.policy["repositories"][row["repo"]]
        data = dict(application=m["name"],kind=row["kind"],version=m["version"],
                    publisher=m["publisher"],platform=m["platform"],arch=m["arch"],
                    sha256=row["sha256"],size_bytes=row["size_bytes"],
                    repository="https://github.com/"+rule["repository"],
                    commit=row["commit"])
        if row["kind"]=="bundle":
            data["packages"] = m["packages"]
        for key in ("run_id","builder","builder_repository","derived_from","trigger_sha256","receipt"):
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

    def pending(self):
        for p in self.inbox.glob("*.json"):
            row = json.loads(p.read_bytes())
            if candidates.managed(self.policy,row):
                publish.checked(row,self.policy)
                yield row

    def recommendations(self, released):
        # A newer, independently published version supersedes a previous withdrawal.
        # Never silently fall through to a different older version on lost evidence.
        moved = json.loads(self.withdrawn.read_bytes()) if self.withdrawn.exists() else {}
        active = current(released.values())
        for key, row in active.items():
            while row["sha256"] in moved:
                target = released.get(moved[row["sha256"]])
                check(target and coordinate(target)==key and version(target)<version(row),"invalid_recommendation")
                row = target
            active[key] = row
        return active, moved

    def previous(self, released, active, moved):
        # Only move a complete release, including every platform in the current set.
        groups = {}
        for row in released.values():
            if row["sha256"] not in moved:
                key = coordinate(row)[:2]
                group = version(row),row["commit"],row["repo"]
                groups.setdefault(key,{}).setdefault(group,{})[coordinate(row)] = row
        result = {}
        for (kind,name), versions in groups.items():
            old = {k:v for k,v in active.items() if k[:2]==(kind,name)}
            if not old or len({(version(v),v["commit"],v["repo"]) for v in old.values()})!=1:
                continue
            first = next(iter(old.values()))
            if not candidates.managed(self.policy,first):
                continue
            rule = self.policy["repositories"][first["repo"]]
            required = rule.get("required_platforms",{}).get(kind+"/"+name,[])
            if not set(required).issubset(k[2] for k in old):
                continue
            for (ver,commit,repo), targets in sorted(versions.items(), reverse=True):
                if ver>=version(first) or repo!=first["repo"] or targets.keys()!=old.keys():
                    continue
                rows = [targets[k] for k in sorted(old)]
                if any(any(pin["sha256"] not in released for pin in r["manifest"].get("packages",[])) for r in rows):
                    continue
                pairs = [[old[coordinate(r)]["sha256"],r["sha256"]] for r in rows]
                key = digest(["withdraw",pairs])
                offer = dict(key=key,application=name,kind=kind,version=first["manifest"]["version"],
                             publisher=first["manifest"]["publisher"],commit=first["commit"],
                             platforms=sorted(k[2] for k in old),dependents=[],
                             repository=self.public(first)["repository"],intent="withdraw",
                             previous_version=rows[0]["manifest"]["version"])
                result[key] = offer, rows, pairs
                break
        return result

    def versions(self, packages):
        released = self.released()
        active, moved = self.recommendations(released)
        previous = self.previous(released,active,moved)
        withdrawable = {a for _,_,pairs in previous.values() for a,_ in pairs}
        rows = []
        for published,entries in ((True,released.values()), (False,self.pending())):
            for r in entries:
                sha = r["sha256"]
                if not published and sha in released:
                    continue
                if r["kind"]+"/"+r["manifest"]["name"] not in packages:
                    continue
                path = (self.art if published else self.inbox)/(sha+".zip")
                try:
                    st = path.lstat()
                    exists = path.is_file() and not path.is_symlink() and st.st_size==r["size_bytes"]
                    created = st.st_mtime_ns//1000000
                except FileNotFoundError:
                    exists,created = False,0
                expected = self.policy["repositories"][r["repo"]].get("required_platforms",{})
                rows.append(dict(self.public(r),created=created,verified=exists,published=published,
                                 required_platforms=expected.get(r["kind"]+"/"+r["manifest"]["name"],[]),
                                 recommended=published and active.get(coordinate(r))==r,
                                 withdrawn=sha in moved,can_withdraw=sha in withdrawable))
        return dict(items=rows)

    def inventory(self):
        released = self.released()
        active, moved = self.recommendations(released)
        previous = self.previous(released,active,moved)
        highest = current(released.values())
        newest = current(r for r in self.pending() if r["sha256"] not in released)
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
            elif nxt and (not old or version(nxt)>version(highest[key])):
                item["candidate"] = self.public(nxt)
                staged[nxt["sha256"]] = item
                m=nxt["manifest"]
                group=kind,name,m["version"],nxt["repo"],nxt["commit"]
                groups.setdefault(group,[]).append((nxt,old,related))
            items.append(item)
        for (kind,name,ver,repo,commit),members in groups.items():
            platforms = sorted(r["manifest"]["platform"] for r,_,_ in members)
            required = self.policy["repositories"][repo].get("required_platforms",{}).get(kind+"/"+name,[])
            missing = set(required).difference(platforms)
            related = {}
            for _,_,others in members:
                for bundle in others:
                    m = bundle["manifest"]
                    related.setdefault((bundle["repo"],m["name"]),set()).add(m["platform"])
            for (bundle_repo,bundle_name),available in related.items():
                rules = self.policy["repositories"][bundle_repo].get("required_platforms",{})
                missing.update(set(rules.get("bundle/"+bundle_name,[])).difference(available))
            if missing:
                for r,_,_ in members:
                    staged[r["sha256"]]["missing_platforms"] = sorted(missing)
                continue
            deps = sorted({b["manifest"]["name"] for _,_,others in members for b in others})
            key = digest([[r["sha256"],old and old["sha256"],sorted(x["sha256"] for x in others)]
                          for r,old,others in members])
            offer = dict(key=key,application=name,kind=kind,version=ver,platforms=platforms,
                         publisher=members[0][0]["manifest"]["publisher"],
                         commit=commit,repository=self.public(members[0][0])["repository"],dependents=deps)
            offers[key] = offer,members
        return dict(items=items,choices=[v[0] for v in offers.values()],
                    withdrawals=[v[0] for v in previous.values()]),offers,released

    def plan(self,key):
        _,offers,released = self.inventory()
        active,moved = self.recommendations(released)
        if key not in offers:
            prev = self.previous(released,active,moved)
            check(key in prev,"stale_option")
            offer, entries, pairs = prev[key]
            items = [dict(self.public(r),previous=offer["version"],status="pending") for r in entries]
            fingerprint = digest([entries,self.policy,pairs])
            summary = dict(offer,items=items,fingerprint=fingerprint)
            save(self.work/(fingerprint+".json"),dict(summary=summary,entries=entries,pairs=pairs))
            return summary
        check(key in offers,"stale_option")
        offer,members = offers[key]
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
            reserved = {version(row) for row in released.values() if coordinate(row) in related_ids}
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
        data = job["plan"]
        items = job["items"]
        entries = data["entries"]
        # Serialize with standalone publishers. Expose the batch to OIS only
        # after every Registry receipt matches its pinned coordinates and SHA.
        with publish.publish_lock(self.art/".publish.lock"):
            _,offers,released=self.inventory()
            if data["summary"].get("intent")=="withdraw":
                pairs = data["pairs"]
                check(digest([entries,self.policy,pairs])==job["fingerprint"],"stale_plan")
                active,moved = self.recommendations(released)
                if not all(moved.get(a)==b for a,b in pairs):
                    prev = self.previous(released,active,moved)
                    check(job["key"] in prev and prev[job["key"]][1:]==(entries,pairs),"stale_plan")
                    for r in entries:
                        publish.checked(r,self.policy)
                        path = self.art/(r["sha256"]+".zip")
                        publish.verify(path,r)
                        distribution.verify(r,path,self.art)
                    moved.update(pairs)
                    save(self.withdrawn,moved)
                for i in items:
                    i["status"]="succeeded"
                return
            if all(r["sha256"] in released for r in entries):
                for i in items:
                    receipt = released[i["sha256"]].get("receipt")
                    check(receipt,"missing_receipt")
                    i["receipt"] = receipt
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
                item["receipt"] = publish.submit(self.policy,r)
                check(item["receipt"]["source"]==items[0]["receipt"]["source"],"source_mismatch")
                item["status"]="acknowledged"
                self.checkpoint(job)
            for item,r in zip(items,entries):
                save(self.art/(r["sha256"]+".json"),dict(r,receipt=item["receipt"]))
            save(acl,access)
            for i in items:
                i["status"]="succeeded"

    def checkpoint(self,job):
        # Status polling holds the same lock. On Windows an open reader can
        # prevent atomic replacement of the job file, even for a short read.
        with self.mutex:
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
        if self.policy.get("source_build"):
            self.builder().recover()
        for p in self.work.glob("dist-op-*.json"):
            job=json.loads(p.read_bytes())
            if job["status"] in ("queued","running"):
                threading.Thread(target=self.execute,args=(job,)).start()

    def builder(self):
        if __package__:
            from .registry_build import SourceBuild
        else:
            from registry_build import SourceBuild
        return SourceBuild(self)

    def request(self,msg,stream=None):
        action=msg["action"]
        if action in ("build_catalog", "build_options", "build_submit", "build_status"):
            return self.builder().request(msg, stream)
        if action=="inventory":
            return self.inventory()[0]
        if action=="versions":
            return self.versions(set(msg["packages"]))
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
                save(path, job)  # Submission already owns the status lock.
                threading.Thread(target=self.execute,args=(job,)).start()
                return dict(status="queued",items=data["summary"]["items"])
            return {k:job[k] for k in ("status","items","code") if k in job}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        try:
            line = self.rfile.readline(8193)
            check(len(line) <= 8192 and line.endswith(b"\n"))
            msg=json.loads(line)
            reply=dict(ok=True,result=self.server.publisher.request(msg, self.rfile))
        except Exception as exc:
            code=str(exc) if str(exc) in {"not_accepted","plan_expired","stale_plan","stale_option",
                                           "immutable_conflict","unpublished_dependency","unmanaged_dependency",
                                           "source_unavailable","build_unavailable"} else "invalid_candidate"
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
