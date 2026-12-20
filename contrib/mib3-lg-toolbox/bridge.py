# -*- coding: utf-8 -*-
# MOI3 GNSS USB Bridge 1.2.0 - GPS from a USB u-blox receiver for VW MIB3 LG (MOI3)
# head units without their own GNSS module. Python 2.7, runs on the head unit.
# Reads the receiver through usbfs, parses NMEA, builds the gnssmgr-ocu position
# record (839 bytes) and sends it to the navigation (navi-al) over KIPC.
# Modes: run (boot worker) | install USB | collect USB | remove USB | sendoff USB
#
# Free software for everyone (MIT License). It is not for sale -
# if you paid for it, you were scammed.
from __future__ import print_function
import os,sys,time,json,stat,struct,array,fcntl,ctypes,errno,select,subprocess,math,calendar,shutil,binascii
BASE='/data/moi3-gnss'
VERSION='1.2.0'
LIVE_DIR='/run/moi3-gnss'
KIPC_SELF=1<<18   # gnssmgr (gnssmgr-ocu main: interface ctor arg)
KIPC_NAVI=1<<25   # navi-al (gnssmgr-ocu TimerEvent destination)
REC_LEN=839
CANDIDATES=(('/lge/app_rw/wlan/wlan_startup.sh','wlanmgr.service'),('/lge/app_rw/bt/btapp_boot.sh','btapp.service'),('/lge/app_rw/bt/prework_btapp.sh','btapp.service'))
UNIT_DIRS=('/etc/systemd/system','/lib/systemd/system')
WANTS='/etc/systemd/system/multi-user.target.wants/'
BEGIN=b'# BEGIN MOI3-GNSS-BRIDGE\n'
END=b'# END MOI3-GNSS-BRIDGE\n'
BLOCK=BEGIN+b'''if [ -f /data/moi3-gnss/enabled ] && [ ! -L /data/moi3-gnss/enabled ] && [ -f /data/moi3-gnss/bridge.py ]; then
    /usr/bin/systemd-run --quiet --no-block --unit=moi3-gnss-bridge --property=Type=simple /usr/bin/python2.7 -B /data/moi3-gnss/bridge.py run >/dev/null 2>&1 || :
fi
'''+END
# ---------------------------------------------------------------- helpers
def rd(path,limit=262144):
    try:
        with open(path,'rb') as f:return f.read(limit)
    except Exception as e:return ('<%s>'%e).encode()
def txt(path,limit=262144):return rd(path,limit).decode('utf-8','replace')
def run(argv,timeout=10):
    try:
        p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT);buf=b'';end=time.time()+timeout
        while True:
            r,_,_=select.select([p.stdout],[],[],0.2)
            if r:
                c=os.read(p.stdout.fileno(),65536)
                if not c:break
                buf+=c
            if time.time()>end:
                try:p.kill()
                except Exception:pass
                buf+=b'\n<timeout>';break
        try:p.wait()
        except Exception:pass
        return p.returncode,buf.decode('utf-8','replace')
    except Exception as e:return -1,'<%s>'%e
def wfile(path,data,mode=0o600):
    if not isinstance(data,bytes):data=data.encode('utf-8','replace')
    tmp=path+'.tmp'
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,mode)
    with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
    os.rename(tmp,path)
libc=ctypes.CDLL(None,use_errno=True)
class _TS(ctypes.Structure):_fields_=[('s',ctypes.c_long),('ns',ctypes.c_long)]
def mono_ms():
    t=_TS();libc.clock_gettime(1,ctypes.byref(t));return t.s*1000+t.ns//1000000
def xattrs(path):
    out={};buf=ctypes.create_string_buffer(4096)
    n=libc.llistxattr(path.encode(),buf,4096)
    if n<=0:return out
    for name in buf.raw[:n].split(b'\0'):
        if not name:continue
        v=ctypes.create_string_buffer(1024);m=libc.lgetxattr(path.encode(),name,v,1024)
        if m>=0:out[name]=v.raw[:m]
    return out
def setx(path,attrs):
    for k,v in attrs.items():
        if libc.lsetxattr(path.encode(),k,v,len(v),0)!=0:raise OSError(ctypes.get_errno(),'setxattr %s on %s'%(k,path))
def mount_opts(mp):
    for l in txt('/proc/mounts').splitlines():
        p=l.split()
        if len(p)>3 and p[1]==mp:return p
    return None
class AppRW(object):
    def __enter__(self):
        e=mount_opts('/lge/app_rw')
        if not e or e[2]!='ext4':raise ValueError('unexpected /lge/app_rw mount: %s'%e)
        self.ro='ro' in e[3].split(',')
        if self.ro:
            c,o=run(['/bin/mount','-o','remount,rw','/lge/app_rw'])
            if c!=0:raise ValueError('remount rw failed: '+o)
        return self
    def __exit__(self,*a):
        if self.ro:run(['/bin/mount','-o','remount,ro','/lge/app_rw'])
def atomic_replace(path,data):
    s=os.lstat(path)
    if not stat.S_ISREG(s.st_mode):raise ValueError('not a regular file: '+path)
    attrs=xattrs(path);tmp=os.path.join(os.path.dirname(path),'.moi3-gnss.tmp')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,stat.S_IMODE(s.st_mode))
    try:
        os.write(fd,data);os.fchmod(fd,stat.S_IMODE(s.st_mode));os.fchown(fd,s.st_uid,s.st_gid);os.fsync(fd)
    finally:os.close(fd)
    setx(tmp,attrs);os.rename(tmp,path)
    d=os.open(os.path.dirname(path),os.O_RDONLY)
    try:os.fsync(d)
    finally:os.close(d)
    if rd(path,1<<20)!=data:raise ValueError('readback mismatch: '+path)
def strip_block(raw):
    if raw.count(BEGIN)==0 and raw.count(END)==0:return raw
    if raw.count(BLOCK)!=1 or raw.count(BEGIN)!=1:raise ValueError('foreign/duplicated MOI3-GNSS block - not touching')
    return raw.replace(BLOCK,b'')
def with_block(raw):
    base=strip_block(raw)
    if base.startswith(b'#!'):
        i=base.index(b'\n')+1;return base[:i]+BLOCK+base[i:]
    return BLOCK+base
# ---------------------------------------------------------------- hook selection
def service_runs_root(unit,script):
    for d in UNIT_DIRS:
        p=os.path.join(d,unit)
        if os.path.isfile(p):
            body=txt(p);user=None;pso=False;refs=[]
            for l in body.splitlines():
                l=l.strip()
                if l.startswith('User='):user=l[5:].strip()
                if l.startswith('PermissionsStartOnly='):pso=l.split('=',1)[1].strip().lower() in ('1','yes','true','on')
                if l.startswith('Exec') and script in l:refs.append(l)
            if not refs:return False,'%s does not run %s'%(p,script),body
            for l in refs:
                k,v=l.split('=',1)
                k=k.strip();v=v.strip()
                if v.startswith('+') or v.startswith('!') or user in (None,'','root'):return True,'%s: %s (User=%s)'%(p,l,user),body
                if pso and k in ('ExecStartPre','ExecStartPost'):return True,'%s: %s (User=%s, PermissionsStartOnly=yes)'%(p,l,user),body
            return False,'%s runs %s as User=%s'%(p,script,user),body
    return False,'unit %s not found'%unit,''
def pick_hook(report):
    for script,unit in CANDIDATES:
        ok,why,body=service_runs_root(unit,script)
        enabled=os.path.exists(WANTS+unit)
        report.append('candidate %s via %s: root=%s enabled=%s - %s'%(script,unit,ok,enabled,why))
        report.append('---- %s\n%s'%(unit,body))
        if ok and enabled and os.path.isfile(script) and not os.path.islink(script):return script
    return None
# ---------------------------------------------------------------- usbfs reader
def _ioc(d,t,nr,size):return (d<<30)|(size<<16)|(ord(t)<<8)|nr
BULK=_ioc(3,'U',2,24);CLAIM=_ioc(2,'U',15,4);RELEASE=_ioc(2,'U',16,4)
def find_ublox():
    base='/sys/bus/usb/devices'
    try:names=sorted(os.listdir(base))
    except Exception:return None
    for d in names:
        p=os.path.join(base,d)
        if txt(p+'/idVendor').strip()!='1546':continue
        try:bus=int(txt(p+'/busnum'));dev=int(txt(p+'/devnum'))
        except ValueError:continue
        for i in sorted(os.listdir(p)):
            ip=os.path.join(p,i)
            if ':' not in i or not os.path.isdir(ip):continue
            for e in os.listdir(ip):
                if e.startswith('ep_') and txt(ip+'/'+e+'/type').strip()=='Bulk' and txt(ip+'/'+e+'/direction').strip()=='in':
                    return dict(node='/dev/bus/usb/%03d/%03d'%(bus,dev),iface=int(txt(ip+'/bInterfaceNumber'),16),ep=int(txt(ip+'/'+e+'/bEndpointAddress'),16),pid=txt(p+'/idProduct').strip())
    return None
def ubx(cls,mid,payload):
    body=struct.pack('<BBH',cls,mid,len(payload))+payload;a=b_=0
    for ch in bytearray(body):a=(a+ch)&0xff;b_=(b_+a)&0xff
    return b'\xb5\x62'+body+struct.pack('BB',a,b_)
UBX_SETUP=(
    ubx(0x06,0x24,struct.pack('<HBB',0x0001,4,0)+b'\0'*32),       # CFG-NAV5: dynamic model 4 = automotive
    ubx(0x06,0x16,struct.pack('<BBBBI',1,3,3,0,0)),                # CFG-SBAS: on, ranging+corrections (EGNOS)
    ubx(0x06,0x01,struct.pack('<BBB',0xF1,0x00,1)),                # CFG-MSG: PUBX,00 every fix (hAcc/vAcc)
)
class Ublox(object):
    def __init__(self,info):
        self.info=info;self.fd=os.open(info['node'],os.O_RDWR)
        fcntl.ioctl(self.fd,CLAIM,struct.pack('I',info['iface']))
        self.buf=ctypes.create_string_buffer(4096);self.obuf=ctypes.create_string_buffer(256)
        self.out_ep=None
    def read(self,timeout_ms=1500):
        req=array.array('B',struct.pack('IIIIQ',self.info['ep'],4096,timeout_ms,0,ctypes.addressof(self.buf)))
        try:n=fcntl.ioctl(self.fd,BULK,req,True)
        except IOError as e:
            if e.errno==errno.ETIMEDOUT:return b''
            raise
        return self.buf.raw[:n]
    def write(self,data,ep=0x01):
        ctypes.memmove(self.obuf,data,len(data))
        req=array.array('B',struct.pack('IIIIQ',ep,len(data),1000,0,ctypes.addressof(self.obuf)))
        return fcntl.ioctl(self.fd,BULK,req,True)
    def close(self):
        try:fcntl.ioctl(self.fd,RELEASE,struct.pack('I',self.info['iface']))
        except Exception:pass
        try:os.close(self.fd)
        except Exception:pass
# ---------------------------------------------------------------- fast start: keep aiding data across power cycles
GPS_EPOCH_MS=315964800000;LEAP_MS=18000
class Aid(object):
    """Stores last position, GPS time offset and the receiver's almanac/ephemeris/ionosphere data
    in /data, and feeds them back to the receiver at start (UBX-AID-INI/HUI/ALM/EPH)."""
    PATH=BASE+'/aid.json'
    def __init__(self,log):
        self.log=log;self.d={}
        try:self.d=json.loads(txt(self.PATH,1<<20))
        except Exception:self.d={}
        if not isinstance(self.d,dict):self.d={}
        self.eph=dict(self.d.get('eph') or {});self.alm=dict(self.d.get('alm') or {});self.hui=self.d.get('hui')
        self.last_pos=0;self.last_poll=0;self.dirty_at=0;self.lock_time=None
    def save(self):
        self.d['eph']=self.eph;self.d['alm']=self.alm;self.d['hui']=self.hui
        try:wfile(self.PATH,json.dumps(self.d,sort_keys=True))
        except Exception as e:self.log('aid save: %r'%e)
    def position(self,st,utcms):
        d=st.d;now=time.time()
        if now-self.last_pos<60 or not utcms or d['lat'] is None:return
        self.last_pos=now
        self.d.update(lat=d['lat'],lon=d['lon'],alt=d['alt'] or 0.0,hacc=d['hacc'] or 20.0,gps_ms=utcms-GPS_EPOCH_MS+LEAP_MS,sys_ms=int(now*1000))
        self.save()
    def poll(self,dev,locked):
        now=time.time()
        if locked and self.lock_time is None:self.lock_time=now
        if not locked or now-self.lock_time<120 or now-self.last_poll<1200:return
        self.last_poll=now
        for mid in (0x02,0x30,0x31):          # HUI, ALM, EPH (poll all satellites)
            try:dev.write(ubx(0x0B,mid,b''));time.sleep(0.05)
            except Exception as e:self.log('aid poll %02x: %r'%(mid,e))
        self.dirty_at=now+8
    def frame(self,cls,mid,payload):
        if cls!=0x0B:return
        h=binascii.hexlify(ubx(cls,mid,payload)).decode('ascii')
        if mid==0x31 and len(payload)==104:self.eph[str(struct.unpack_from('<I',payload,0)[0])]=h
        elif mid==0x30 and len(payload)==40:self.alm[str(struct.unpack_from('<I',payload,0)[0])]=h
        elif mid==0x02 and len(payload)==72:self.hui=h
    def tick(self):
        if self.dirty_at and time.time()>=self.dirty_at:
            self.dirty_at=0;self.save();self.log('aid stored: eph=%d alm=%d hui=%s'%(len(self.eph),len(self.alm),bool(self.hui)))
    def inject(self,dev):
        d=self.d
        if d.get('lat') is None:self.log('aid: nothing stored yet (first start)');return
        now_ms=int(time.time()*1000);gap=now_ms-int(d.get('sys_ms',0))
        time_ok=0<=gap<30*86400000
        flags=0x01|0x20;week=tow=0;tacc=0
        if time_ok:
            g=int(d['gps_ms'])+gap;week=g//604800000;tow=g%604800000;flags|=0x02
            tacc=min(60000,5000+gap//86400000*3000)          # RTC drift allowance
        pay=struct.pack('<iiiIHHIiIIiII',int(round(d['lat']*1e7)),int(round(d['lon']*1e7)),int(round(d.get('alt',0)*100)),
                        300000,0,week&0xffff,tow,0,tacc,0,0,0,flags)
        sent=['ini']
        try:dev.write(ubx(0x0B,0x01,pay));time.sleep(0.05)
        except Exception as e:self.log('aid ini: %r'%e);return
        frames=[]
        if time_ok and self.hui:frames.append(self.hui)
        if time_ok:frames+=list(self.alm.values());sent.append('alm%d'%len(self.alm))
        if time_ok and gap<4*3600000:frames+=list(self.eph.values());sent.append('eph%d'%len(self.eph))
        for h in frames:
            try:dev.write(binascii.unhexlify(h));time.sleep(0.01)
            except Exception as e:self.log('aid frame: %r'%e);break
        self.log('aid injected %s (off for %.1f h, time %s)'%('+'.join(sent),gap/3600000.0,'ok' if time_ok else 'unknown'))
def split_stream(pending,on_line,on_ubx):
    """Splits a mixed NMEA/UBX byte stream; returns the unconsumed tail."""
    while True:
        i=pending.find(b'$');j=pending.find(b'\xb5\x62')
        if j>=0 and (i<0 or j<i):
            if len(pending)<j+6:return pending[j:]
            ln=struct.unpack_from('<H',pending,j+4)[0]
            if ln>1024:pending=pending[j+2:];continue
            if len(pending)<j+8+ln:return pending[j:]
            fr=pending[j:j+8+ln];pending=pending[j+8+ln:]
            if ubx(bytearray(fr)[2],bytearray(fr)[3],fr[6:6+ln])==fr:on_ubx(bytearray(fr)[2],bytearray(fr)[3],fr[6:6+ln])
            continue
        if i<0:return b''
        k=pending.find(b'\n',i)
        if k<0:return pending[i:] if len(pending)-i<512 else b''
        on_line(pending[i:k].strip().decode('ascii','replace'));pending=pending[k+1:]
# ---------------------------------------------------------------- NMEA -> gnssmgr-ocu record
def nmea_ok(line):
    if not line.startswith('$') or '*' not in line:return False
    body,cs=line[1:].rsplit('*',1);x=0
    for ch in body:x^=ord(ch)
    try:return int(cs[:2],16)==x
    except ValueError:return False
def dm(v,h):
    if not v:return None
    d=int(float(v)/100);m=float(v)-d*100;r=d+m/60.0
    return -r if h in ('S','W') else r
class State(object):
    def __init__(self):
        self.d=dict(hacc=None,vacc=None,valid=False,lat=None,lon=None,alt=None,speed_kn=None,course=None,fixq=0,used=0,hdop=None,pdop=None,vdop=None,mode=1,inview=0,time=None,date=None)
        self.sentences=0;self.seq=0;self.last_status=4;self.new_rmc=False;self.heading=None;self.locked=False;self.bad_since=None
        self.sky={};self.used_prns={}       # (talker,prn) -> [elev,az,snr,seen]; talker -> (set of used PRNs, seen)
    def feed(self,line):
        if not nmea_ok(line):return
        self.sentences+=1;f=line[1:].split('*')[0].split(',');t='PUBX' if f[0]=='PUBX' else f[0][2:]
        d=self.d
        try:
            if t=='RMC':
                self.new_rmc=True
                d['time']=f[1] or d['time'];d['valid']=f[2]=='A';d['lat']=dm(f[3],f[4]);d['lon']=dm(f[5],f[6])
                d['speed_kn']=float(f[7]) if f[7] else None;d['course']=float(f[8]) if f[8] else None;d['date']=f[9] or d['date']
            elif t=='GGA':
                d['fixq']=int(f[6] or 0);d['used']=int(f[7] or 0);d['hdop']=float(f[8]) if f[8] else None;d['alt']=float(f[9]) if f[9] else None
            elif t=='GSA':
                self.used_prns[f[0][:2]]=(set(int(x) for x in f[3:15] if x.strip().isdigit()),time.time())
                d['mode']=int(f[2] or 1);d['pdop']=float(f[15]) if f[15] else None;d['hdop']=float(f[16]) if f[16] else d['hdop'];d['vdop']=float(f[17]) if f[17] else None
            elif t=='PUBX' and len(f)>10 and f[1]=='00':
                d['hacc']=float(f[9]) if f[9] else None;d['vacc']=float(f[10]) if f[10] else None
            elif t=='GSV':
                d['inview']=int(f[3] or 0);now=time.time()
                for i in range(4,len(f)-3,4):
                    if not f[i].strip().isdigit():continue
                    num=lambda x:int(x) if x.strip().lstrip('-').isdigit() else None
                    self.sky[(f[0][:2],int(f[i]))]=[num(f[i+1]),num(f[i+2]),num(f[i+3]),now]
        except (ValueError,IndexError):pass
    def live(self):
        """Satellites seen in the last 10 s, for the Mod Center GPS view (tmpfs, no flash writes)."""
        now=time.time();used=set()
        for talker,(prns,seen) in self.used_prns.items():
            if now-seen<10:used|=set((talker,p) for p in prns)|set(('GN',p) for p in prns)
        sats=[]
        for (talker,prn),(el,az,snr,seen) in sorted(self.sky.items()):
            if now-seen>10:continue
            sats.append(dict(sys=talker,prn=prn,el=el,az=az,snr=snr,used=(talker,prn) in used or ('GN',prn) in used))
        for k in [k for k,v in self.sky.items() if now-v[3]>60]:del self.sky[k]
        d=self.d
        return dict(t=now,version=VERSION,valid=d['valid'],mode=d['mode'],used=d['used'],inview=d['inview'],hacc=d['hacc'],vacc=d['vacc'],hdop=d['hdop'],
                    lat=d['lat'],lon=d['lon'],alt=d['alt'],speed_kmh=None if d['speed_kn'] is None else round(d['speed_kn']*1.852,1),course=d['course'],
                    utc=(d['date'] or '')+' '+(d['time'] or ''),locked=self.locked,sats=sats)
    def update_lock(self):
        """Start sending only after a trustworthy 3D fix; keep going while valid; re-arm after 30 s without fix."""
        d=self.d;now=time.time()
        good=d['valid'] and d['mode']==3 and d['used']>=5 and (d['hacc'] is None or d['hacc']<=20.0)
        if d['valid']:self.bad_since=None
        elif self.bad_since is None:self.bad_since=now
        if not self.locked and good:self.locked=True
        if self.locked and self.bad_since and now-self.bad_since>30:self.locked=False
        return self.locked and d['valid']
    def record(self):
        """839-byte packed record in the layout of gnssmgr-ocu's output to navi-al (KIPC dest 1<<25)."""
        d=self.d;self.seq=(self.seq+1)&0xffff
        mono=mono_ms()
        fix=0 if not d['valid'] else (3 if d['mode']==3 else 2)
        spd=(d['speed_kn'] or 0.0)*0.514444
        if d['course'] is not None and spd>1.0:self.heading=d['course']   # keep last real heading when slow/standing
        crs=self.heading if self.heading is not None else 0.0
        Y=M=D=h=mi=s=0;utcms=0
        if d['date'] and d['time'] and len(d['date'])==6 and len(d['time'])>=6:
            D=int(d['date'][0:2]);M=int(d['date'][2:4]);Y=2000+int(d['date'][4:6]);h=int(d['time'][0:2]);mi=int(d['time'][2:4]);s=int(float(d['time'][4:]))
            utcms=int(calendar.timegm((Y,M,D,h,mi,s,0,0,0))*1000+(float(d['time'][4:])-s)*1000)
        gps_ms=(utcms-315964800000+18000) if utcms else 0          # GPS = UTC + 18 s (leap seconds)
        week=gps_ms//604800000 if gps_ms>0 else 0;itow=gps_ms%604800000 if gps_ms>0 else 0
        hacc=int((d['hacc'] if d['hacc'] is not None else (d['hdop'] or 10)*5.0)*1000);vacc=int((d['vacc'] if d['vacc'] is not None else (d['vdop'] or 10)*5.0)*1000)
        def i32(x):return max(-2**31,min(2**31-1,int(round(x))))
        def dop(x):return 0 if x is None else min(0x3fff,int(round(x*100)))
        status=1 if fix else 4          # gnssmgr-ocu: POS_GNSS status raw1->1 (valid), raw0->4
        info=(63 if fix>2 else 31)|(0x40 if self.last_status==1 else 0);self.last_status=status
        rec=struct.pack('<QQiIIHhB',0,mono,0,0,info,self.seq,0,1)
        rec+=struct.pack('<IiiiiIiii',fix,i32((d['lat'] or 0)*1e7),i32((d['lon'] or 0)*1e7),i32((d['alt'] or 0)*1000),i32(crs*1000),i32(spd*100),
                         i32(spd*math.cos(math.radians(crs))*100),i32(spd*math.sin(math.radians(crs))*100),0)
        rec+=struct.pack('<HHHHH',dop(d['hdop']),dop(d['vdop']),dop(d['pdop']),0,0)
        rec+=struct.pack('<IiHHHBBBBBQBBBIII',itow,0,week&0xffff,4 if utcms else 0,Y,M,D,h,mi,s,utcms,min(255,d['used']),min(255,d['inview']),min(255,d['inview']),0,min(hacc,0xffffffff),min(vacc,0xffffffff))
        assert len(rec)==0x79,len(rec)
        rec+=b'\0'*(0x33b-len(rec))+struct.pack('<III',status,1,0)
        assert len(rec)==REC_LEN
        return rec
# ---------------------------------------------------------------- KIPC sender
class Kipc(object):
    """/dev/css send: ioctl(fd,0,{u64 src,u64 dst,u32 len,u32 pad,u64 data}) - layout from gnssmgr-ocu 0xcd50."""
    def __init__(self):
        self.fd=os.open('/dev/css',os.O_RDWR);self.buf=ctypes.create_string_buffer(1024)
    def send(self,data):
        ctypes.memset(self.buf,0,1024);ctypes.memmove(self.buf,data,len(data))
        pkt=array.array('B',struct.pack('<QQIIQ',KIPC_SELF,KIPC_NAVI,len(data),0,ctypes.addressof(self.buf)))
        return fcntl.ioctl(self.fd,0,pkt,True)
def write_live(obj):
    if not os.path.isdir(LIVE_DIR):os.mkdir(LIVE_DIR,0o755)
    tmp=LIVE_DIR+'/live.json.tmp'
    with open(tmp,'w') as f:f.write(json.dumps(obj))
    os.chmod(tmp,0o644);os.rename(tmp,LIVE_DIR+'/live.json')
def send_enabled():
    return rd(BASE+'/send',8).strip()==b'1'
# ---------------------------------------------------------------- worker (normal boot)
class Log(object):
    def __init__(self,path):self.path=path
    def __call__(self,msg):
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path)>512*1024:os.rename(self.path,self.path+'.1')
            with open(self.path,'ab') as f:f.write(('%s %s\n'%(time.strftime('%Y-%m-%d %H:%M:%S'),msg)).encode('utf-8','replace'))
        except Exception:pass
def snapshot(tag):
    out=['==== %s  %s  version=%s'%(tag,time.strftime('%Y-%m-%d %H:%M:%S'),VERSION),'cmdline: '+txt('/proc/cmdline').strip()]
    for pid in os.listdir('/proc'):
        if not pid.isdigit():continue
        cmd=txt('/proc/%s/cmdline'%pid,4096).replace('\0',' ').strip()
        if not any(k in cmd for k in ('gnssmgr','navi','/alm','naviengine','carif','moi3-gnss')):continue
        st=txt('/proc/%s/status'%pid,8192);uid=[l for l in st.splitlines() if l.startswith(('Uid:','CapEff:'))]
        fds=[]
        try:
            for fd in os.listdir('/proc/%s/fd'%pid):
                try:
                    t=os.readlink('/proc/%s/fd/%s'%(pid,fd))
                    if t.startswith('/dev/') or 'socket' in t:fds.append(t)
                except Exception:pass
        except Exception as e:fds.append('<%s>'%e)
        out.append('pid=%s %s\n  %s\n  smack=%s\n  fds=%s'%(pid,cmd,' | '.join(uid),txt('/proc/%s/attr/current'%pid,256).strip('\0\n '),sorted(set(fds))))
    for u in ('gnssmgr-csr.service','navi-al.service','naviengine.service','moi3-gnss-bridge.service'):
        out.append('---- systemctl %s\n%s'%(u,run(['/bin/systemctl','show',u,'-p','ActiveState','-p','SubState','-p','MainPID','-p','User'])[1]))
    out.append('---- journal gnssmgr-csr\n'+run(['/bin/journalctl','-u','gnssmgr-csr.service','-b','--no-pager','-n','300'],15)[1])
    out.append('---- journal navi-al\n'+run(['/bin/journalctl','-u','navi-al.service','-b','--no-pager','-n','150'],15)[1])
    return '\n'.join(out)+'\n'
def worker():
    log=Log(BASE+'/bridge.log');log('worker start %s pid=%d'%(VERSION,os.getpid()))
    st=State();dev=None;last_status=0;raw_lines=0;snap_done=False;start=time.time();rec_logged=0
    try:wfile(BASE+'/snapshot_boot.txt',snapshot('boot+0s'))
    except Exception as e:log('snapshot0: %s'%e)
    pending=b'';kipc=None;sent=0;errs=0;sending=send_enabled();log('sending to navi-al: %s'%sending)
    aid=Aid(log);opened=None;first_fix=None;last_live=0;live_err=0
    while True:
        try:
            if not snap_done and time.time()-start>90:
                snap_done=True
                try:wfile(BASE+'/snapshot_90s.txt',snapshot('boot+90s'))
                except Exception as e:log('snapshot90: %s'%e)
            if dev is None:
                info=find_ublox()
                if not info:
                    try:write_live(dict(t=time.time(),version=VERSION,receiver=False,sats=[]))
                    except Exception:pass
                    time.sleep(2);continue
                try:
                    dev=Ublox(info);log('u-blox opened %s'%info)
                    for m in UBX_SETUP:
                        try:log('UBX cfg %s -> %r'%(m[2:4].encode('hex') if hasattr(m,'encode') else m[2:4].hex(),dev.write(m)))
                        except Exception as e:log('UBX cfg failed: %r'%e)
                    try:aid.inject(dev)
                    except Exception as e:log('aid inject: %r'%e)
                    opened=time.time();first_fix=None
                except Exception as e:log('open %s: %s'%(info,e));time.sleep(5);continue
            try:chunk=dev.read()
            except IOError as e:
                log('read error %s - reopening'%e);dev.close();dev=None;time.sleep(2);continue
            pending+=chunk
            def on_line(line):
                if raw_lines<300:log('NMEA '+line)
                st.feed(line)
            raw_lines+=pending.count(b'\n') if raw_lines<300 else 0
            pending=split_stream(pending,on_line,aid.frame)
            if len(pending)>4096:pending=b''
            if st.d['valid'] and first_fix is None and opened:
                first_fix=time.time();log('FIRST FIX %.0f s after the receiver was opened'%(first_fix-opened))
            aid.poll(dev,st.locked and st.d['valid']);aid.tick()
            if sending and st.new_rmc:
                st.new_rmc=False
                if st.update_lock():
                    try:
                        if kipc is None:kipc=Kipc();log('KIPC /dev/css opened')
                        rec=st.record();r=kipc.send(rec);sent+=1;errs=0
                        try:aid.position(st,struct.unpack_from('<Q',rec,0x62)[0])
                        except Exception as e:log('aid pos: %r'%e)
                        if sent<=10 or sent%600==0:log('KIPC sent #%d ret=%r'%(sent,r))
                    except Exception as e:
                        errs+=1;log('KIPC send error #%d: %r'%(errs,e))
                        if errs>=30:sending=False;log('KIPC: too many errors - sending disabled until reboot')
            if time.time()-last_live>=2:
                last_live=time.time()
                try:
                    lv=st.live();lv.update(sending=sending,sent=sent,receiver=True)
                    write_live(lv)
                except Exception as e:
                    if live_err<3:live_err+=1;log('live: %r'%e)
            if time.time()-last_status>=10:
                last_status=time.time();rec=st.record();d=st.d
                status=dict(time=time.strftime('%Y-%m-%d %H:%M:%S'),version=VERSION,sending=sending,sent=sent,locked=st.locked,hacc=d['hacc'],heading=st.heading,sentences=st.sentences,valid=d['valid'],lat=d['lat'],lon=d['lon'],alt=d['alt'],
                            speed_kmh=None if d['speed_kn'] is None else round(d['speed_kn']*1.852,1),course=d['course'],used=d['used'],inview=d['inview'],hdop=d['hdop'],mode=d['mode'])
                wfile(BASE+'/status.json',json.dumps(status,indent=1,sort_keys=True))
                log('STATUS %s'%json.dumps(status,sort_keys=True))
                if d['valid'] and rec_logged<20:log('RECORD %s'%rec[:0x79].encode('hex') if hasattr(rec,'encode') else rec[:0x79].hex());rec_logged+=1
        except Exception as e:
            log('loop error: %r'%e);time.sleep(3)
# ---------------------------------------------------------------- USB modes
def install(usb):
    rep=['MOI3 GNSS bridge install (%s)'%VERSION]
    try:
        if os.path.islink(BASE):raise ValueError('symlink at '+BASE)
        if not os.path.isdir(BASE):os.mkdir(BASE,0o700)
        hook=pick_hook(rep)
        if not hook:raise ValueError('no suitable root boot script found - nothing changed')
        raw=rd(hook,1<<20);base=strip_block(raw)
        if not os.path.exists(BASE+'/hook.orig'):
            wfile(BASE+'/hook.orig',base);wfile(BASE+'/hook.json',json.dumps(dict(path=hook,mode=os.stat(hook).st_mode,xattrs={k.decode():v.encode('hex') if hasattr(v,'encode') else v.hex() for k,v in xattrs(hook).items()})))
        shutil.copyfile(os.path.join(usb,'gnss-bridge','bridge.py'),BASE+'/bridge.py.tmp');os.chmod(BASE+'/bridge.py.tmp',0o600);os.rename(BASE+'/bridge.py.tmp',BASE+'/bridge.py')
        wfile(BASE+'/enabled','1\n');wfile(BASE+'/send','1\n')
        new=with_block(raw)
        if new!=raw:
            with AppRW():atomic_replace(hook,new)
        rep.append('HOOK=%s'%hook);rep.append('RESULT=OK - restart the unit; the bridge starts at the next normal boot')
    except Exception as e:
        rep.append('RESULT=FAILED: %r'%e)
    wfile(os.path.join(usb,'GNSS-BRIDGE-INSTALL.txt'),'\n'.join(rep)+'\n',0o644)
def collect(usb):
    out=os.path.join(usb,'GNSS-BRIDGE-LOGS')
    if not os.path.isdir(out):os.mkdir(out)
    n=[]
    for name in ('bridge.log','bridge.log.1','status.json','aid.json','snapshot_boot.txt','snapshot_90s.txt','hook.json','send'):
        p=os.path.join(BASE,name)
        if os.path.isfile(p):shutil.copyfile(p,os.path.join(out,name));n.append(name)
    wfile(os.path.join(out,'00_COLLECT.txt'),'collected %s at %s\n'%(n,time.strftime('%Y-%m-%d %H:%M:%S')),0o644)
def remove(usb):
    rep=['MOI3 GNSS bridge removal']
    try:
        changed=[]
        for script,unit in CANDIDATES:
            if os.path.isfile(script):
                raw=rd(script,1<<20);base=strip_block(raw)
                if base!=raw:
                    with AppRW():atomic_replace(script,base)
                    changed.append(script)
        if os.path.isdir(BASE) and not os.path.islink(BASE):shutil.rmtree(BASE)
        rep.append('cleaned hooks: %s'%changed);rep.append('RESULT=OK - restart the unit')
    except Exception as e:rep.append('RESULT=FAILED: %r'%e)
    wfile(os.path.join(usb,'GNSS-BRIDGE-REMOVE.txt'),'\n'.join(rep)+'\n',0o644)
if __name__=='__main__':
    mode=sys.argv[1]
    if mode=='run':worker()
    elif mode=='install':install(sys.argv[2])
    elif mode=='collect':collect(sys.argv[2])
    elif mode=='remove':remove(sys.argv[2])
    elif mode=='sendoff':
        wfile(BASE+'/send','0\n');wfile(os.path.join(sys.argv[2],'GNSS-BRIDGE-SENDOFF.txt'),'sending disabled - restart the unit\n',0o644)
