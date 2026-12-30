"""One-shot delivery for an existing gateway. No new listener or native edge identity.

Only the site operator configures the package and issues the corresponding
OIS invitation. A progress report is never a grant or evidence of ownership.
"""
import hashlib
import hmac
import os
from datetime import datetime
import json
from pathlib import Path
import re
import secrets

from manager.state import Grant, now
from sdk.contract import digest, fields, label, require

STEPS = ('claimed', 'paired', 'registered', 'tunnel', 'verified', 'switched', 'restored')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def profile(site, name):
    item = site.get('edge_adoption', {}).get(name)
    require(item and name in site.get('network', {}).get('edges', {}), 'unknown_edge')
    require(re.fullmatch('[0-9a-f]{64}', item['sha256']), 'invalid_package')
    return item


def authorize(site, name, actor):
    grant = Grant(site, actor)
    for action in ('manage_network', 'edge_installer'):
        grant.approved(action, {})
    require(grant.has('edges', name), 'edge_denied')


def package(cfg):
    path = Path(cfg['package'])
    require(path.is_absolute() and path.resolve() == path and path.is_file()
            and path.stat().st_size <= 64 * 1024 * 1024, 'invalid_package')
    body = path.read_bytes()
    require(sha(body) == cfg['sha256'], 'invalid_package')
    return body


def summary(db, site, edge):
    if edge not in site.get('edge_adoption', {}):
        return {}
    row = db.get('edge_adoption', edge, False) or {}
    phase = row.get('phase', 'available')
    active = row.get('expires_at', 0) > now()
    if phase == 'issued' and not active:
        phase = 'available'
    return {'adoption': phase, 'can_adopt': phase in ('available', 'issued', 'restored')
            or not active and phase not in ('switched', 'verified')}


def issue(db, site, actor, name, url):
    cfg = profile(site, name)
    authorize(site, name, actor)
    package(cfg)
    ticket = secrets.token_urlsafe(32)
    expires = now() + 600000
    with db.atomic():
        require(summary(db, site, name)['can_adopt'], 'already_enrolled')
        db.put('edge_adoption', name, dict(actor=actor, config=digest(cfg), phase='issued',
               ticket=sha(ticket.encode()), expires_at=expires, issued_at=now()))
    # Do not place the ticket in HTTP URLs, receipts or the child process argv.
    boot = """import hashlib,json,os,subprocess,sys,tempfile,urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*a,**k): return None
if os.geteuid(): sys.exit('Run as root on the gateway')
url,edge,ticket,expected=%r
r=urllib.request.Request(url,json.dumps(dict(mode='existing',edge=edge,phase='download')).encode(),
 {'Authorization':'Bearer '+ticket,'Content-Type':'application/json'})
try:
 with urllib.request.build_opener(NoRedirect).open(r,timeout=90) as f: data=f.read(67108865)
except urllib.error.HTTPError as exc:
 if exc.code==403: sys.exit('Command is no longer valid. Get another one in DevOps when ready.')
 raise
if hashlib.sha256(data).hexdigest()!=expected: sys.exit('Invalid installer digest')
with tempfile.TemporaryDirectory() as work:
 p=os.path.join(work,'install.pyz')
 with open(p,'xb') as f: f.write(data)
 sys.exit(subprocess.run([sys.executable,'-IB',p],input=json.dumps([url,edge,ticket]).encode()).returncode)
""" % ((url+'/edge/enroll', name, ticket, cfg['sha256']),)
    import base64
    encoded = base64.b64encode(boot.encode()).decode()
    command = "printf '%s' '"+encoded+"' | base64 -d | sudo python3 -IB -"
    return dict(mode='existing', command=command, install_script=boot, expires_at=expires,
                sha256=cfg['sha256'])


def receipt(cfg, job):
    # Only a site-issued, short-lived OIS invitation for this particular claim.
    path = Path(cfg['package']).with_suffix('.invite')
    if not path.exists():
        return {}
    require(path.resolve() == path and not path.stat().st_mode & 0o077, 'denied')
    item = json.loads(path.read_bytes())
    expiry = datetime.fromisoformat(item['expires_at'].replace('Z', '+00:00'))
    if item['claim'] != job['claim'] or expiry.timestamp() * 1000 <= now():
        return {}
    return {k: item[k] for k in ('pairing_id', 'poll_token', 'expires_at')}


def notify(cfg, claim):
    # A trusted operator can watch this file instead of polling or leaving an
    # invitation open. Its contents alone grant no access. Only publish after
    # the new claim has committed. Retried claims reuse the same wake-up.
    if not cfg.get('notify_claim'):
        return
    path = Path(cfg['package']).with_suffix('.request')
    require(path.is_absolute() and path.resolve() == path, 'invalid_package')
    if path.exists():
        require(path.read_text(encoding='ascii') == claim, 'already_enrolled')
        return
    temp = path.with_suffix('.'+secrets.token_hex(16))
    with temp.open('x', encoding='ascii') as out:
        os.chmod(temp, 0o600)
        out.write(claim)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)


def callback(db, headers, req):
    fields(req, 'mode edge phase', 'claim public_key snapshot')
    name = label(req['edge'])
    phase = req['phase']
    match = re.fullmatch('Bearer ([a-zA-Z0-9_-]{43})', headers.get('Authorization', ''))
    require(match, 'denied')
    proof = sha(match[1].encode())
    with db.atomic():
        site = db.site()
        cfg = profile(site, name)
        job = db.get('edge_adoption', name, False)
        require(job and job.get('expires_at', 0) > now() and job['config'] == digest(cfg), 'denied')
        authorize(site, name, job['actor'])
        if phase == 'download':
            require(job['phase'] == 'issued' and hmac.compare_digest(job['ticket'], proof), 'denied')
        elif phase == 'claimed' and job['phase'] == 'issued':
            require(hmac.compare_digest(job['ticket'], proof), 'denied')
            for k in ('claim', 'snapshot'):
                require(re.fullmatch('[0-9a-f]{64}', req.get(k, '')), 'invalid_input')
            require(re.fullmatch('[A-Za-z0-9+/]{43}=', req.get('public_key', '')), 'invalid_input')
            job.pop('ticket')
            require(req['claim'] != proof,'invalid_input')
            job.update(req, expires_at=now()+3600000, last_seen=now())
            db.put('edge_adoption', name, job)
        else:
            require(job.get('claim') and hmac.compare_digest(job['claim'], proof), 'denied')
            if phase == 'invitation':
                require(job['phase'] == 'claimed', 'denied')
                return receipt(cfg, job)
            require((phase in STEPS and STEPS.index(phase) - STEPS.index(job['phase']) in (0, 1))
                    or (phase == 'restored' and job['phase'] == 'verified'),
                    'invalid_input')
            if job['phase'] != phase:
                job.update(phase=phase, last_seen=now())
                db.put('edge_adoption', name, job)
            if phase != 'claimed':
                return {'phase': phase}
    if phase == 'claimed':
        notify(cfg, job['claim'])
        return {'phase': phase}
    return package(cfg)
