"""Direct HTTPS access for the RedLine Sales admin console."""
import ipaddress, os, re, ssl, subprocess, tempfile, sys
from pathlib import Path
from panel_adapter import Failure
from http.server import ThreadingHTTPServer

def host_value(mode, value):
    value=value.strip().lower().rstrip('.')
    if mode=='ip':
        try: return str(ipaddress.IPv4Address(value))
        except ValueError: raise Failure('Enter a valid IPv4 address.')
    if mode!='domain' or len(value)>253 or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',value):
        raise Failure('Enter a domain only, without https://, port or path.')
    return value

def settings(s):
    return s.get('web_access') or {'mode':'local','host':'127.0.0.1','port':8765}

def address(s):
    cfg=settings(s); scheme='http' if cfg['mode']=='local' else 'https'
    return f"{scheme}://{cfg['host']}:{cfg['port']}/"

def context(path):
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(path)); return ctx

def checked_pem(path,cfg):
    context(path)
    flag='-checkip' if cfg['mode']=='ip' else '-checkhost'
    p=subprocess.run(['openssl','x509','-in',str(path),'-noout',flag,cfg['host']],capture_output=True,text=True)
    # openssl -checkhost can report mismatch with success exit status.
    if p.returncode or 'does match certificate' not in p.stdout or subprocess.run(['openssl','x509','-in',str(path),'-noout','-checkend','0'],capture_output=True).returncode:
        raise Failure('TLS certificate does not match the selected host or is expired.')

def make_cert(root,cfg):
    root=Path(root); dest=root/'web-tls.pem'
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        p=Path(tmp); san=('IP:' if cfg['mode']=='ip' else 'DNS:')+cfg['host']
        subprocess.run(['openssl','req','-x509','-newkey','rsa:3072','-nodes','-days','365','-subj','/CN='+cfg['host'],'-addext','subjectAltName='+san,'-keyout',str(p/'key'),'-out',str(p/'cert')],check=True,capture_output=True)
        combined=p/'combined'; combined.write_bytes((p/'cert').read_bytes()+(p/'key').read_bytes()); os.chmod(combined,0o600)
        checked_pem(combined,cfg); os.replace(combined,dest)
    return dest

def import_cert(s,root,data):
    cfg=settings(s)
    if cfg['mode']=='local': raise Failure('Configure IP/domain first.')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        p=Path(tmp)/'cert.pem'; p.write_bytes(data); os.chmod(p,0o600); checked_pem(p,cfg); os.replace(p,Path(root)/'web-tls.pem')
    s.set('web_tls_kind','imported')

def ask(text):
    return input('\033[1;36m➜ '+text+'\033[0m' if sys.stdout.isatty() else text)

def configure_access(s,root):
    old=settings(s)
    print('\033[1;36m[ WEB ACCESS ]\033[0m\n  [1] Server IP (HTTPS)\n  [2] Domain (HTTPS)\n  [3] Local SSH tunnel')
    choice=ask('Select [1/2/3; Enter = keep]: ').strip()
    if not choice: return
    if choice not in ('1','2','3'): raise Failure('Invalid access mode.')
    mode={'1':'ip','2':'domain','3':'local'}[choice]
    if mode=='local': cfg={'mode':mode,'host':'127.0.0.1','port':8765}
    else:
        host=host_value(mode,ask('Public IPv4 address: ' if mode=='ip' else 'Web domain: '))
        port=ask('HTTPS port [8765]: ').strip() or '8765'
        if not port.isdecimal() or not 1024<=int(port)<=65535: raise Failure('Choose a port from 1024 to 65535.')
        cfg={'mode':mode,'host':host,'port':int(port)}
        if not (old['mode']==mode and old['host']==host and (Path(root)/'web-tls.pem').is_file()):
            make_cert(root,cfg); s.set('web_tls_kind','self-signed')
        print('HTTPS enabled. Self-signed certificates require verification; use tls-import for a trusted certificate. Restrict firewall access to your admin IP.')
    s.set('web_access',cfg); print('Web address:',address(s))

def info(s,root):
    cfg=settings(s)
    print('\033[1;31m══ REDLINE SALES | WEB INFO ══\033[0m')
    print('Name: RedLine Sales\nURL:',address(s),'\nUsername: admin\nPassword:', 'set (hidden; use redline-sales password to reset)' if s.get('web_hash') else 'not configured')
    print('Mode:',cfg['mode'],'| Port:',cfg['port'])
    if cfg['mode']!='local':
        print('TLS:',s.get('web_tls_kind') or 'unknown')
        p=Path(root)/'web-tls.pem'
        if p.is_file(): subprocess.run(['openssl','x509','-in',str(p),'-noout','-fingerprint','-sha256','-enddate'],check=True)

class WebServer(ThreadingHTTPServer):
    """TLS handshake runs in the request thread, with bounded connection count."""
    def __init__(self, addr, handler, tls=None):
        import threading
        self.tls=tls; self.slots=threading.BoundedSemaphore(32)
        super().__init__(addr,handler)
    def get_request(self):
        sock,addr=super().get_request(); sock.settimeout(15); return sock,addr
    def process_request(self,request,client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request); return
        try: super().process_request(request,client_address)
        except BaseException: self.slots.release(); raise
    def process_request_thread(self,request,client_address):
        try:
            if self.tls:
                try: request=self.tls.wrap_socket(request,server_side=True)
                except (OSError,ssl.SSLError): self.shutdown_request(request); return
            super().process_request_thread(request,client_address)
        finally: self.slots.release()
