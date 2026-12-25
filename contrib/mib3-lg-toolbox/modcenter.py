# -*- coding: utf-8 -*-
# MOI3 Mod Center 2.8 - GEM control panel for the MOI3 mods (VW MIB3 LG / MOI3). Python 2.7 on the unit.
#  * boot hook (with boot counter -> safe mode after 4 unfinished boots in a row)
#  * loads a small agent into the HMI that fixes GEM "script" buttons in memory (GEM runs them as
#    "cmd /c ..." on non-QNX systems); nothing on disk is changed for that
#  * daemon: executes requests from the GEM buttons (GPS bridge / climate on-off, logs, reboot) and
#    keeps readable status views (/data/moi3-modcenter/view)
# Modes: install USB | run (boot daemon) | remove USB
# Free software (MIT License). Not for sale.
from __future__ import print_function
import os,sys,re,time,json,stat,socket,signal,struct,shutil,imp,glob,hashlib,zipfile,tempfile,subprocess
VERSION='2.8.8'
LANG='en'   # 'en' in the English build
BASE='/data/moi3-modcenter'
AGENT_DIR=BASE+'/agent'
REQ=BASE+'/req'
VIEW=BASE+'/view'
ESD='/vw/ESD/MIB3_Toolbox.esd'
OLD_ESDS=('/vw/ESD/MOI3_Mody.esd',)
GNSS='/data/moi3-gnss'
CLIMATE='/data/moi3-hmi-climate'
SPORT='/data/moi3-sport-page2'
TYRE='/data/moi3-hmi-tyretemp'
SLDIR=BASE+'/smartlink'
STORE=BASE+'/pkgs'
# Mod packages kept on the unit; installed/removed with each mod's OWN unchanged installer.
BOOT_PKGS={
 'tyre_install':   ('tyre/TyreTemp.pkg','6e4175c32fe0526d3db067ef60fe0cfe55e2a2fe77b081c02a496cd1b82eecba','permanent','tyre/bootstrap.py'),
 'tyre_remove':    ('tyre/TyreTemp.pkg','6e4175c32fe0526d3db067ef60fe0cfe55e2a2fe77b081c02a496cd1b82eecba','remove','tyre/bootstrap.py'),
 'climate_install':('climate/Climate.pkg','4993b91d55867a5c1177576db1cf61ae5834aea7f2f9bba867ba7776129a3bec','permanent','climate/bootstrap.py'),
 'climate_remove': ('climate/remove.pkg', '66c68caa61c41579b89f36d7f4052e96a3d27c4e221e23e6d48be793be96f962','remove','climate/bootstrap.py'),
 'sport_install':  ('sport/ExtendedSportMonitor.pkg','25091a4b2d5f87bad474921c972e2b29fdde2f486d0b7f294c4c114188a42a6b','permanent','sport/bootstrap.py'),
 'sport_remove':   ('sport/ExtendedSportMonitor.pkg','25091a4b2d5f87bad474921c972e2b29fdde2f486d0b7f294c4c114188a42a6b','remove','sport/bootstrap.py')}
SL_PKGS={'install':('install.pkg','c66559523ced609abe1c3865348004274042e75c1dd764b5dd5e4732603325d6'),
         'full':('full.pkg','1a4b8f0eeabd2d2aa6fb3275af3dafc3493e652d9390ea73d2aff64ff81ac75f'),
         'remove':('remove.pkg','b2109a054d7c24e77997e6162888162393d013ed46844952d23e2e48b34bc040')}
DURATION=0
COLORS={'color_purple': '8C3CFF custom', 'color_magenta': 'C83CFF custom', 'color_pink': 'FF082A', 'color_red': 'FF0003', 'color_orange': 'FF5804', 'color_yellow': 'FFC600', 'color_lime': '95FF03', 'color_green': '13FF31', 'color_sky': '20FFC8', 'color_lavender': '1A47FF', 'color_white': 'FFFFFF custom', 'color_factory': 'factory'}
HERE=os.path.dirname(os.path.abspath(__file__))
br=imp.load_source('moi3_modcenter_lib',os.path.join(HERE,'bridge.py'))
BEGIN=b'# BEGIN MOI3-MODCENTER\n'
END=b'# END MOI3-MODCENTER\n'
BLOCK=BEGIN+b'''if [ -f /data/moi3-modcenter/modcenter.py ] && [ ! -L /data/moi3-modcenter ]; then
    moi3_n=0
    if [ -f /data/moi3-modcenter/bootcount ]; then read -r moi3_n < /data/moi3-modcenter/bootcount || moi3_n=0; fi
    case "$moi3_n" in ''|*[!0-9]*) moi3_n=0;; esac
    moi3_n=$((moi3_n+1))
    echo "$moi3_n" > /data/moi3-modcenter/bootcount 2>/dev/null || :
    if [ "$moi3_n" -ge 4 ] && [ ! -f /data/moi3-modcenter/safemode ]; then
        echo "boot $moi3_n" > /data/moi3-modcenter/safemode 2>/dev/null || :
        if [ -f /data/moi3-hmi-climate/enabled ]; then echo 0 > /data/moi3-hmi-climate/enabled 2>/dev/null || :; fi
        if [ -f /data/moi3-sport-page2/enabled ]; then echo 0 > /data/moi3-sport-page2/enabled 2>/dev/null || :; fi
        if [ -f /data/moi3-hmi-tyretemp/enabled ]; then echo 0 > /data/moi3-hmi-tyretemp/enabled 2>/dev/null || :; fi
        rm -f /data/moi3-gnss/enabled 2>/dev/null || :
    fi
    /usr/bin/systemd-run --quiet --no-block --unit=moi3-modcenter --property=Type=simple /usr/bin/python2.7 -B /data/moi3-modcenter/modcenter.py run >/dev/null 2>&1 || :
    if [ -f /data/moi3-modcenter/src/control/cluster_manager.py ] && [ ! -f /data/moi3-modcenter/safemode ]; then
        /usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager --property=Type=simple /usr/bin/python2.7 -B /data/moi3-modcenter/src/control/cluster_manager.py run >/dev/null 2>&1 || :
    fi
fi
'''+END
# Blocks written by earlier Mod Center versions (replaced on update, removed on uninstall).
_CM=b'''    if [ -f /data/moi3-modcenter/src/control/cluster_manager.py ] && [ ! -f /data/moi3-modcenter/safemode ]; then
        /usr/bin/systemd-run --quiet --no-block --unit=moi3-cluster-manager --property=Type=simple /usr/bin/python2.7 -B /data/moi3-modcenter/src/control/cluster_manager.py run >/dev/null 2>&1 || :
    fi\n'''
_TY=b'''        if [ -f /data/moi3-hmi-tyretemp/enabled ]; then echo 0 > /data/moi3-hmi-tyretemp/enabled 2>/dev/null || :; fi\n''';_SP=b'''        if [ -f /data/moi3-sport-page2/enabled ]; then echo 0 > /data/moi3-sport-page2/enabled 2>/dev/null || :; fi\n'''
_PREV=BLOCK.replace(_CM,b'')
OLD_BLOCKS=[_PREV,_PREV.replace(_TY,b''),_PREV.replace(_TY,b'').replace(_SP,b'')]   # 2.8.8, 1.1-2.0.x, 1.0
HOOKS=[c[0] for c in br.CANDIDATES]
SCRIPTS=('offroad_on.sh','offroad_off.sh','offroad_icon_next.sh','offroad_icon_prev.sh','info_offroad.sh','uiscan.sh','car_probe.sh','car_send.sh','info_car.sh','carscan.sh','carscan_save.sh','aa_region.sh','aa_read.sh','info_aa.sh','color_purple.sh','color_magenta.sh','color_pink.sh','color_red.sh','color_orange.sh','color_yellow.sh','color_lime.sh','color_green.sh','color_sky.sh','color_lavender.sh','color_white.sh','color_factory.sh','color_info.sh','info_color.sh','status.sh','gps.sh','gps_live.sh','gps_on.sh','gps_off.sh','climate_on.sh','climate_off.sh','sport_on.sh','sport_off.sh','smartlink_on.sh','smartlink_full.sh','smartlink_off.sh','gps_install.sh','gps_remove.sh','gps_test_nospeed.sh','gps_test_off.sh','tyre_on.sh','tyre_off.sh','tyre_install.sh','tyre_remove.sh','info_tyre.sh','climate_install.sh','climate_remove.sh','sport_install.sh','sport_remove.sh','info_gps.sh','info_climate.sh','info_sport.sh','info_smartlink.sh','logs.sh','safe_off.sh','reboot.sh','do_reboot.sh')

def log(msg):
    try:
        p=BASE+'/modcenter.log'
        if os.path.isfile(p) and os.path.getsize(p)>256*1024:os.rename(p,p+'.1')
        with open(p,'a') as f:f.write('%s %s\n'%(time.strftime('%Y-%m-%d %H:%M:%S'),msg))
    except Exception:pass
def strip_block(raw):
    if raw.count(BEGIN)==0 and raw.count(END)==0:return raw
    for known in [BLOCK]+OLD_BLOCKS:
        if raw.count(known)==1 and raw.count(BEGIN)==1 and raw.count(END)==1:return raw.replace(known,b'')
    # Block from any other Mod Center version: remove every complete BEGIN..END pair whose body is ours.
    if raw.count(BEGIN)!=raw.count(END) or raw.count(BEGIN)>3:
        raise ValueError('foreign/duplicated MOI3-MODCENTER block - not touching')
    out=raw
    while BEGIN in out:
        a=out.index(BEGIN);b=out.find(END,a)
        if b<0 or out.find(BEGIN,a+1,b)>=0:
            raise ValueError('foreign/duplicated MOI3-MODCENTER block - not touching')
        body=out[a:b]
        if b'/data/moi3-modcenter/modcenter.py' not in body or len(body)>4000:
            raise ValueError('foreign/duplicated MOI3-MODCENTER block - not touching')
        out=out[:a]+out[b+len(END):]
    return out
def with_block(raw):
    base=strip_block(raw)
    if base.startswith(b'#!'):
        i=base.index(b'\n')+1;return base[:i]+BLOCK+base[i:]
    return BLOCK+base
# ---------------------------------------------------------------- HMI discovery / attach (same method as the climate mod)
def proc_stamp(pid):
    raw=br.rd('/proc/%d/stat'%pid,8192).decode('ascii','replace')
    return raw[raw.rfind(')')+2:].split()[19]
def find_hmi():
    for name in os.listdir('/proc'):
        if not name.isdigit():continue
        pid=int(name)
        try:
            cmd=br.rd('/proc/%d/cmdline'%pid,65536)
            if b'de.vw.mib.MIBMain' not in cmd.split(b'\0'):continue
            if os.path.basename(os.readlink('/proc/%d/exe'%pid))!='java':continue
            st=br.txt('/proc/%d/status'%pid,65536)
            caught=re.search(r'^SigCgt:\s+([0-9a-fA-F]+)',st,re.M)
            if not caught or not int(caught.group(1),16)&(1<<(signal.SIGQUIT-1)):continue
            uid=int(re.search(r'^Uid:\s+\d+\s+(\d+)',st,re.M).group(1));gid=int(re.search(r'^Gid:\s+\d+\s+(\d+)',st,re.M).group(1))
            try:label=br.rd('/proc/%d/attr/current'%pid,256).strip().decode('ascii')
            except Exception:label=None
            if label and not re.match(r'^[A-Za-z0-9_.:-]{1,128}$',label):label=None
            return dict(pid=pid,stamp=proc_stamp(pid),uid=uid,gid=gid,label=label)
        except Exception:continue
    return None
def alive(who):
    try:return proc_stamp(who['pid'])==who['stamp']
    except Exception:return False
def own(path,who,mode):
    os.chown(path,who['uid'],who['gid']);os.chmod(path,mode)
    if who['label']:br.setx(path,{b'security.SMACK64':who['label'].encode('ascii')})
def attach(who,jar,directory,seconds):
    pid=who['pid'];trigger='/tmp/.attach_pid%d'%pid;sockpath='/tmp/.java_pid%d'%pid;owned=None
    def ready():
        try:
            s=os.lstat(sockpath);return stat.S_ISSOCK(s.st_mode) and s.st_uid==who['uid']
        except OSError:return False
    try:
        if not ready():
            fd=os.open(trigger,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            try:os.fchown(fd,who['uid'],who['gid']);owned=os.fstat(fd).st_ino
            finally:os.close(fd)
            if who['label']:br.setx(trigger,{b'security.SMACK64':who['label'].encode('ascii')})
            if not alive(who):raise ValueError('HMI changed before signal')
            os.kill(pid,signal.SIGQUIT)
            until=time.time()+6
            while time.time()<until and alive(who) and not ready():time.sleep(.05)
        if not alive(who) or not ready():raise ValueError('HotSpot attach socket unavailable')
        s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.settimeout(8)
        euid,egid=os.geteuid(),os.getegid()
        try:
            os.setegid(who['gid']);os.seteuid(who['uid'])
            s.connect(sockpath)
            peer=struct.unpack('3i',s.getsockopt(socket.SOL_SOCKET,17,12))
            if peer[0]!=pid or peer[1]!=who['uid']:raise ValueError('attach peer differs')
            s.sendall(('1\0load\0instrument\0false\0'+jar+'='+jar+'|'+directory+'|'+str(seconds)+'|gemfix\0').encode('ascii'));raw=b''
            while len(raw)<8192:
                part=s.recv(4096)
                if not part:break
                raw+=part
        finally:os.seteuid(euid);os.setegid(egid);s.close()
        lines=raw.decode('ascii','replace').splitlines()
        if len(lines)<2 or lines[0]!='0' or lines[1] not in ('0','return code: 0'):raise ValueError('agent attach reply %r'%lines[:4])
        return lines
    finally:
        if owned is not None:
            try:
                st=os.lstat(trigger)
                if st.st_ino==owned and stat.S_ISREG(st.st_mode):os.unlink(trigger)
            except OSError:pass
# ---------------------------------------------------------------- boot worker (runs once)
# ---------------------------------------------------------------- readable views for the GEM scripts
def label(path,lab):
    try:br.setx(path,{b'security.SMACK64':lab})
    except Exception as e:pass
def put_view(name,text):
    tmp=VIEW+'/.'+name+'.tmp'
    with open(tmp,'w') as f:f.write(text if text.endswith('\n') else text+'\n')
    os.chmod(tmp,0o644);label(tmp,b'_');os.rename(tmp,VIEW+'/'+name)
def rdtxt(p,limit=65536):
    try:
        if not os.path.isfile(p):return ''
        with open(p,'rb') as f:return f.read(limit).decode('utf-8','replace')
    except Exception:return ''
def jload(p):
    try:return json.loads(rdtxt(p))
    except Exception:return None
def yn(b):return 'YES' if b else 'NO'
def unit_active(unit):
    c,o=br.run(['/bin/systemctl','is-active',unit],5)
    return (o if isinstance(o,str) else o.decode('ascii','replace')).strip()=='active'
SYS={'GP':'GPS','GL':'GLO','GA':'GAL','GB':'BDS','BD':'BDS','GN':'GNS','GQ':'QZS'}
def gps_live():
    lv=jload('/run/moi3-gnss/live.json')
    if lv and time.time()-lv.get('t',0)>15:lv=dict(stale=True)
    return lv
def fixname(lv):
    if not lv.get('valid'):return 'no fix'
    return {3:'3D',2:'2D'}.get(lv.get('mode'),'fix')
def fmt_acc(lv):
    h=lv.get('hacc')
    if h is not None:return '+-%.1f m'%h
    if lv.get('hdop') is not None:return 'HDOP %.1f'%lv['hdop']
    return '-'
def gps_line(lv):
    t=time.strftime('%H:%M:%S')
    if not os.path.isfile(GNSS+'/bridge.py'):return t+'  GPS bridge is not installed'
    if not lv:return t+'  no data from the GPS bridge (switched off?)'
    if lv.get('stale'):return t+'  GPS bridge is not responding'
    if not lv.get('receiver'):return t+'  u-blox receiver not connected'
    sats=lv.get('sats') or []
    strong=len([s for s in sats if (s.get('snr') or 0)>0])
    sp=lv.get('speed_kmh')
    return '%s  %-9s uses %d sats, sees %d (with signal %d)  %s  %s'%(t,fixname(lv),lv.get('used') or 0,len(sats),strong,fmt_acc(lv),'' if sp is None else '%d km/h'%sp)
def gps_view(lv):
    out=['GPS on USB - what the receiver sees   (%s)'%time.strftime('%H:%M:%S')]
    if not os.path.isfile(GNSS+'/bridge.py'):return '\n'.join(out+['GPS bridge is not installed.'])
    if not os.path.isfile(GNSS+'/enabled'):out.append('GPS bridge is OFF (GPS on USB button: ON).')
    if not lv:return '\n'.join(out+['No data - the bridge is not running or is still starting.'])
    if lv.get('stale'):return '\n'.join(out+['GPS bridge is not responding (data older than 15 s).'])
    if not lv.get('receiver'):return '\n'.join(out+['u-blox receiver not connected (check USB / hub).'])
    out.append('Fix: %s   satellites in solution: %d   accuracy: %s'%(fixname(lv),lv.get('used') or 0,fmt_acc(lv)))
    if lv.get('lat') is not None and lv.get('lon') is not None:
        out.append('Position: %.5f %s  %.5f %s   alt. %s m'%(abs(lv['lat']),'N' if lv['lat']>=0 else 'S',abs(lv['lon']),'E' if lv['lon']>=0 else 'W','-' if lv.get('alt') is None else '%.0f'%lv['alt']))
    out.append('Speed: %s   course: %s   HDOP: %s'%('-' if lv.get('speed_kmh') is None else '%d km/h'%lv['speed_kmh'],'-' if lv.get('course') is None else '%.0f'%lv['course'],'-' if lv.get('hdop') is None else '%.1f'%lv['hdop']))
    out.append('To navigation: %s (%s positions sent)%s'%(yn(lv.get('sending')),lv.get('sent',0),'' if lv.get('locked') else ' - waiting for a reliable fix'))
    if lv.get('tune'):out.append('TEST SETTINGS: %s'%json.dumps(lv.get('tune')))
    sats=sorted(lv.get('sats') or [],key=lambda s:-(s.get('snr') or 0))
    out.append('')
    out.append('SYS  PRN  ELEW  AZYM  SYGNAL')
    for s in sats[:24]:
        snr=s.get('snr')
        bar='#'*int((snr or 0)/4)
        out.append('%-4s %3d  %4s  %4s  %s %-12s %s'%(SYS.get(s.get('sys'),s.get('sys')),s.get('prn',0),'-' if s.get('el') is None else '%d'%s['el'],'-' if s.get('az') is None else '%03d'%s['az'],
                   ' --' if snr is None else '%2ddB'%snr,bar,'<- used' if s.get('used') else ''))
    if not sats:out.append('(the receiver does not see any satellite yet)')
    return '\n'.join(out)
def gemfix_state():
    t=rdtxt(AGENT_DIR+'/gemfix.log')
    if 'PATCHED' in t or 'REDEFINED' in t:return 'OK'
    if 'differs' in t:return 'different GEM.jar - script buttons do not work'
    if 'transformer installed' in t:return 'ready (active once GEM is opened)'
    return 'not loaded'
def smartlink_procs():
    cp=aa=False
    for n in os.listdir('/proc'):
        if not n.isdigit():continue
        try:
            with open('/proc/%s/cmdline'%n,'rb') as f:c=f.read(4096).replace(b'\0',b' ')
        except Exception:continue
        if b'/data/smartlink/' not in c and b'/run/smartlink/' not in c:continue
        if b'androidauto' in c or b'AndroidAuto' in c:aa=True
        else:cp=True
    return cp,aa
TB={'climate':'3.7','sport':'1.0.1','tyre':'1.0.6','smartlink':'1.0.2','gps':'1.2.1'}   # versions shipped in this Toolbox
def vtuple(v):
    try:return tuple(int(x) for x in re.findall(r'\d+',v))
    except Exception:return ()
def tb_note(kind,v):
    have,ship=vtuple(v),vtuple(TB[kind])
    if not have or not ship:return v
    if have<ship:return '%s - UPDATE AVAILABLE to %s (REMOVE, then INSTALL)'%(v,TB[kind]) if kind!='gps' else '%s - UPDATE AVAILABLE to %s (Install_and_tests > INSTALL)'%(v,TB[kind])
    if have>ship:return '%s (newer than in the Toolbox: %s)'%(v,TB[kind])
    return v+' (up to date)'
def sport_version():
    m=re.search(r"^VERSION='([^']+)'",rdtxt(SPORT+'/runtime.py',65536),re.M)
    if m:return tb_note('sport',m.group(1))
    return '? (cannot be read)'
def tyre_version():
    rel=(jload(TYRE+'/state.json') or {}).get('release','')
    m=re.match(r'^hmi-tyretemp-(.+)$',rel or '')
    return tb_note('tyre',m.group(1)) if m else '? (cannot be read)'
SL_FP={'846a57c4a4c2a956163f8e70fed21c917e6dd396c215dc095eea6602d05394fd':('1.0.2','LITE'),
       '0d5de1ac197ca131432b980370df0324f83bca4245fb3201204cc16cf2ae19d2':('1.0.2','full'),
       '5ba4aba87bc3dce88e26276d7ca53b0e88f77d0151fc98b0ca80c27a30cf5872':('1.0.1','LITE')}
def smartlink_version():
    try:
        with open('/data/smartlink/carplay/carplay_settings.py','rb') as f:h=hashlib.sha256(f.read()).hexdigest()
    except Exception:return '?'
    v=SL_FP.get(h)
    return '%s %s'%(tb_note('smartlink',v[0]),v[1]) if v else 'unknown (not 1.0.1/1.0.2)'
CLIMATE_JARS={'22060480cb7a5cbafd69244bd38633373297f0c1d657fc1dd3519384668ff33f':'3.7','58636866715e7bbcebc5b125b8b43df0256b14059d16faa090719abd0f0f00c7':'3.6',
 '99eb2ee644f7015effaacb7c1f3185d7fccfd2c4bc98fa104b80a6a4de789a27':'3.5','1efcedadee672a215e067a7de32e65c1d08143ead856b0be49c7565f61e4137d':'3.4',
 '8b5c384fbbd84954e5d094a778e0cc338f8ada341145fc6b9c9c8659d47bea8f':'3.3','1676b6da8c7162f87875dd381268ff2e6e003dbe5035c4baf0c6cb23d5231ff5':'3.2',
 'f123985bab231c29d8ca0b6d5baae5ea8b4fd2c0629e576491d8996a09b0d621':'3.1','22fb139e74c944900dd6545ad6bfe43ca2df7990e15a24c85236a11a231f88fc':'3.0',
 '929dbe89e2b2cde58e09bed29e082cad4e0e921a76b13481cb2763112c972c67':'1.0'}
def climate_version():
    try:
        with open(CLIMATE+'/app/climate.jar','rb') as f:h=hashlib.sha256(f.read()).hexdigest()
    except Exception:return '?'
    v=CLIMATE_JARS.get(h)
    return tb_note('climate',v) if v else 'unknown (not a Toolbox version; the Toolbox has %s)'%TB['climate']
CNAMES={'color_purple':'purple','color_magenta':'magenta','color_pink':'pink (VW)','color_red':'red (VW)','color_orange':'orange (VW)',
        'color_yellow':'yellow (VW)','color_lime':'lime (VW)','color_green':'green (VW)','color_sky':'sky blue (VW)','color_lavender':'lavender (VW)','color_white':'white'}
def status_view():
    out=['MIB3 Toolbox - installed version: %s'%VERSION,'As of: %s'%time.strftime('%Y-%m-%d %H:%M:%S')]
    safe=os.path.isfile(BASE+'/safemode')
    out.append('Safe mode: %s'%('YES - mods disabled after several failed starts' if safe else 'NO'))
    out.append('GEM fix: %s'%gemfix_state())
    out.append('')
    out.append('--- GPS on USB')
    if os.path.isfile(GNSS+'/bridge.py'):
        ver=re.search(r"VERSION='([^']+)'",rdtxt(GNSS+'/bridge.py',4096));lv=gps_live()
        out.append('Bridge %s   enabled: %s   running: %s'%(tb_note('gps',ver.group(1)) if ver else '?',yn(os.path.isfile(GNSS+'/enabled')),yn(unit_active('moi3-gnss-bridge'))))
        out.append(gps_line(lv)[10:])
    else:out.append('not installed (GPS_on_USB -> INSTALL)')
    out.append('')
    out.append("--- Climate (dual zone, seats, pop-ups; based on James111223's mod)")
    if os.path.isfile(CLIMATE+'/app/climate.jar'):
        en=rdtxt(CLIMATE+'/enabled',8).strip()=='1'
        st=jload('/run/moi3-hmi-climate/status.json') or {}
        out.append('Version: %s'%climate_version())
        out.append('Enabled: %s   state: %s'%(yn(en),st.get('status','-')))
    else:out.append('not installed (Climate -> INSTALL)')
    out.append('')
    out.append('--- Extended Sport Monitor (author James111223)')
    if os.path.isdir(SPORT) and (glob.glob(SPORT+'/*.jar') or glob.glob(SPORT+'/*/*.jar') or os.path.isfile(SPORT+'/enabled')):
        en=rdtxt(SPORT+'/enabled',8).strip()=='1'
        rt=jload(SPORT+'/runtime.json') or {}
        out.append('Version: %s'%sport_version())
        out.append('Enabled: %s   state: %s'%(yn(en),rt.get('status','-')))
    else:out.append('not installed (Sport_Monitor -> INSTALL)')
    out.append('')
    out.append('--- Tyre temperature (TPMS, author James111223)')
    if os.path.isfile(TYRE+'/enabled'):
        en=rdtxt(TYRE+'/enabled',8).strip()=='1'
        st=jload('/run/moi3-hmi-tyretemp/status.json') or {}
        out.append('Version: %s'%tyre_version())
        out.append('Enabled: %s   state: %s'%(yn(en),st.get('status','-')))
    else:out.append('not installed (Tyre_temperature -> INSTALL)')
    out.append('')
    out.append('--- CarPlay / Android Auto (SmartLink, author James111223)')
    if os.path.isdir('/data/smartlink'):
        cp,aa=smartlink_procs()
        out.append('Installed: YES, version %s'%smartlink_version())
        out.append('CarPlay (multitouch, contacts): %s'%('running' if cp else 'not running / waiting for a phone'))
        out.append('Android Auto (full screen):     %s'%('running' if aa else 'not running / waiting for a phone'))
        out.append('Settings: App-Connect menu in the radio.')
    elif os.path.isfile(SLDIR+'/install.pkg'):out.append('not installed (CarPlay_AA -> INSTALL LITE or FULL, USB stick needed)')
    else:out.append('not installed')
    out.append('')
    out.append('--- Offroad tab (prototype)')
    out.append(offroad_state())
    out.append('')
    out.append('--- Screen colour')
    cc=rdtxt(BASE+'/color.txt').strip()
    out.append('Saved: %s'%(([CNAMES.get(k,k) for k,v in COLORS.items() if v==cc] or [cc])[0] if cc else 'factory blue'))
    out.append('')
    out.append('--- Wireless Android Auto (region)')
    out.append('Activated: %s'%(time.strftime('%Y-%m-%d %H:%M',time.localtime(os.path.getmtime(BASE+'/aa_region_after.txt'))) if os.path.isfile(BASE+'/aa_region_after.txt') else 'NO (from the Toolbox)'))
    last=rdtxt(VIEW+'/last.txt').strip()
    if last:out+=['','--- Last command',last]
    return '\n'.join(out)
# ---------------------------------------------------------------- requests from the GEM buttons
def start_bridge():
    if unit_active('moi3-gnss-bridge'):return 'already running'
    c,o=br.run(['/usr/bin/systemd-run','--quiet','--no-block','--unit=moi3-gnss-bridge','--property=Type=simple','/usr/bin/python2.7','-B',GNSS+'/bridge.py','run'],10)
    return 'uruchomiony' if c==0 else 'start failed: %s'%o
def usb_target():
    for l in rdtxt('/proc/mounts').splitlines():
        p=l.split()
        if len(p)>3 and p[2] in ('vfat','exfat','texfat','ntfs','fuseblk','msdos') and (p[1].startswith('/tmp/USB/') or p[1].startswith('/media/') or p[1].startswith('/run/media/')) and 'rw' in p[3].split(','):
            return p[1]
    return None
def collect_logs():
    usb=usb_target()
    if not usb:return 'No USB stick found (FAT32/exFAT). Insert a stick and try again.'
    out=os.path.join(usb,'MOI3-LOGS-'+time.strftime('%Y%m%d-%H%M%S'));os.mkdir(out)
    n=0
    files=[BASE+'/reboot.log',GNSS+'/bridge.log',GNSS+'/bridge.log.1',GNSS+'/status.json',GNSS+'/aid.json','/run/moi3-gnss/live.json',
           '/run/moi3-hmi-climate/status.json',CLIMATE+'/state.json',CLIMATE+'/enabled',
           BASE+'/modcenter.log',BASE+'/modcenter.log.1',AGENT_DIR+'/gemfix.log',AGENT_DIR+'/color.log',AGENT_DIR+'/offroad.log',AGENT_DIR+'/carscan_summary.txt',AGENT_DIR+'/carscan.log',BASE+'/aa_region_before.txt',BASE+'/aa_region_after.txt',BASE+'/bootcount',BASE+'/safemode']
    files+=[SPORT+'/runtime.json',SPORT+'/state.json',SPORT+'/enabled']+glob.glob(SPORT+'/*.log')
    files+=[TYRE+'/state.json',TYRE+'/enabled','/run/moi3-hmi-tyretemp/status.json']+glob.glob(TYRE+'/*.log')
    files+=glob.glob('/data/smartlink/*/*.json')+glob.glob('/run/smartlink/*/*.json')+glob.glob('/run/smartlink/*/*.log')+glob.glob('/data/smartlink/*/*.log')
    files+=glob.glob(CLIMATE+'/*.log')
    for f in files:
        try:
            if os.path.isfile(f) and not os.path.islink(f) and os.path.getsize(f)<4*1024*1024:
                shutil.copyfile(f,os.path.join(out,f.strip('/').replace('/','_')));n+=1
        except Exception as e:log('log copy %s: %r'%(f,e))
    for name,text in (('status.txt',status_view()),('gps.txt',gps_view(gps_live()))):
        with open(os.path.join(out,name),'w') as fh:fh.write(text+'\n')
    c,o=br.run(['/bin/sh','-c','journalctl -b --no-pager -n 20000 -o short-monotonic 2>&1 | grep -iE "MOI3|CLIMATE|SMARTLINK|GNSS|reboot|shutdown|Exception" | tail -n 2000'],25)
    with open(os.path.join(out,'journal.txt'),'w') as fh:fh.write(o if isinstance(o,str) else o.decode('utf-8','replace'))
    os.system('sync')
    return 'Saved %d files to %s'%(n+3,out)
def reboot_later(sec=5):
    """Restart through a separate systemd unit (survives the shutdown of this daemon); logged to reboot.log."""
    os.system('sync')
    c,o=br.run(['/usr/bin/systemd-run','--quiet','--no-block','--unit=moi3-reboot-%d'%int(time.time()),'--property=Type=simple','/bin/sh',BASE+'/do_reboot.sh',str(sec)],10)
    log('reboot helper started rc=%s %s'%(c,(o or '').strip()[:200]))
def usb_install_root():
    """SmartLink's installer accepts only the real USB mount /tmp/USB/PORT1|2/PART1 (as in its USB package)."""
    for l in rdtxt('/proc/mounts').splitlines():
        p=l.split()
        if len(p)>3 and re.match(r'^/tmp/USB/PORT[12]/PART1$',p[1]) and re.match(r'^/dev/(?:block/)?sd[a-z]+[0-9]*$',p[0]) and 'rw' in p[3].split(','):return p[1]
    return None
def smartlink_run(kind,usb=None):
    """Runs SmartLink's OWN unchanged installer/remover (engine.py / remove.py) from the stored, checksum-verified
    package - the same programs its USB packages run, with all their checks. Returns (ok, message)."""
    name,want=SL_PKGS[kind];pkg=SLDIR+'/'+name
    if not os.path.isfile(pkg):return False,'The stored SmartLink package (%s) is missing - install the Toolbox again.'%name
    with open(pkg,'rb') as f:raw=f.read()
    if hashlib.sha256(raw).hexdigest()!=want:return False,'The stored SmartLink package is damaged.'
    out=SLDIR+'/result'
    if os.path.isdir(out):shutil.rmtree(out)
    os.mkdir(out,0o700)
    root=tempfile.mkdtemp(prefix='smartlink-modcenter-',dir='/run');os.chmod(root,0o700)
    try:
        import io
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            index=json.loads(z.read('manifest.json'))
            files=index['files']
            if set(z.namelist())!=set(files)|set(('manifest.json',)):return False,'SmartLink package: content mismatch.'
            for n,h in files.items():
                if '\\' in n or n.startswith('/') or any(p in ('','..','.') for p in n.split('/')):return False,'SmartLink package: bad path.'
                data=z.read(n)
                if hashlib.sha256(data).hexdigest()!=h:return False,'SmartLink package: bad checksum.'
                p=root+'/'+n
                if not os.path.isdir(os.path.dirname(p)):os.makedirs(os.path.dirname(p),0o700)
                fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,'wb') as f:f.write(data)
        argv=['/usr/bin/python2.7','-B',root+'/remove.py',root,out] if kind=='remove' else ['/usr/bin/python2.7','-B',root+'/engine.py',root,usb,'vw','install']
        started=time.time()
        p=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,preexec_fn=lambda:os.umask(0o077))
        o=p.communicate()[0];rc=p.returncode
        log('smartlink %s rc=%s out=%r'%(kind,rc,o[-2000:]))
        msg=''
        for n in ('SmartLink-Error.txt','SmartLink-Removed.txt'):
            for d_ in (out,usb):
                if d_ and os.path.isfile(d_+'/'+n) and os.path.getmtime(d_+'/'+n)>=started-1:msg+=rdtxt(d_+'/'+n).replace(u'\ufeff','').strip()+'\n'
        return rc==0,(msg or ('rc=%s'%rc)).strip()
    finally:shutil.rmtree(root,ignore_errors=True)
def run_bootstrap(key):
    """Climate / Sport Monitor: their own bootstrap installer (the code from their USB packages, unchanged)
    with their own package; they require the real USB stick mount, like in their USB packages."""
    rel,want,mode,boot=BOOT_PKGS[key];pkg=STORE+'/'+rel;boot=STORE+'/'+boot
    if not (os.path.isfile(pkg) and os.path.isfile(boot)):return False,'The stored package is missing - install the Toolbox again.'
    with open(pkg,'rb') as f:
        if hashlib.sha256(f.read()).hexdigest()!=want:return False,'The stored package is damaged.'
    usb=usb_install_root()
    if not usb:return False,"A USB stick (FAT32) is needed in the radio's USB port - insert any stick and press again."
    started=time.time()
    p=subprocess.Popen(['/usr/bin/python2.7','-B',boot,pkg,mode,usb],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,preexec_fn=lambda:os.umask(0o077))
    o=p.communicate()[0];rc=p.returncode
    log('%s rc=%s out=%r'%(key,rc,o[-1500:]))
    msg=''
    for n in ('HMI-CLIMATE-INSTALL.json','CLIMATE-PACKAGE-ERROR.json','EXTENDED-SPORT-MONITOR-INSTALL.json','EXTENDED-SPORT-MONITOR-REMOVE.json','EXTENDED-SPORT-MONITOR-PACKAGE-ERROR.json','HMI-TYRETEMP-INSTALL.json','TYRETEMP-PACKAGE-ERROR.json'):
        f=usb+'/'+n
        if os.path.isfile(f) and os.path.getmtime(f)>=started-1:
            j=jload(f) or {}
            if j.get('error') or j.get('success') is False:msg+='%s: %s\n'%(n,j.get('error') or j.get('detail') or 'blad')
    if '9.2-inch' in msg or '9.2-inch' in (o.decode('utf-8','replace') if isinstance(o,bytes) else (o or '')):
        msg='This mod works only on the 9.2" screen - it will not be installed on the 8" screen.'
    return rc==0,(msg or 'rc=%s'%rc).strip()
def gnss_tool(mode):
    src=STORE+'/gnss/bridge.py'
    if not os.path.isfile(src):return False,'The stored GPS bridge is missing - install the Toolbox again.'
    tmp=tempfile.mkdtemp(prefix='moi3-gnss-',dir='/run')
    try:
        os.mkdir(tmp+'/gnss-bridge');shutil.copyfile(src,tmp+'/gnss-bridge/bridge.py')
        c,o=br.run(['/usr/bin/python2.7','-B',src,mode,tmp],60)
        rep=rdtxt(tmp+'/GNSS-BRIDGE-%s.txt'%mode.upper())
        log('gnss %s rc=%s %s'%(mode,c,rep.strip()[-500:]))
        ok=c==0 and 'RESULT=OK' in rep
        return ok,([l for l in rep.splitlines() if l.startswith('RESULT=')] or ['rc=%s'%c])[0]
    finally:shutil.rmtree(tmp,ignore_errors=True)
# ---------------------------------------------------------------- screen colour (TEST)
CSTATE={'who':None,'key':None}
def color_request(cmd):
    who=CSTATE['who']
    if who is None or not alive(who):
        who=find_hmi();CSTATE['who']=who
    if not who:return 'Cannot see the radio HMI - try again in a moment.'
    key=(who['pid'],who['stamp'])
    if not os.path.isdir(AGENT_DIR):
        os.mkdir(AGENT_DIR,0o700);own(AGENT_DIR,who,0o700)
    res=AGENT_DIR+'/color.res'
    try:os.unlink(res)
    except OSError:pass
    br.wfile(AGENT_DIR+'/color.req',cmd);own(AGENT_DIR+'/color.req',who,0o600)
    if CSTATE['key']!=key:
        jar=AGENT_DIR+'/color.jar';shutil.copyfile(BASE+'/color.jar',jar);own(jar,who,0o600)
        log('color attach reply %r'%attach(who,jar,AGENT_DIR,DURATION));CSTATE['key']=key
    until=time.time()+12
    while time.time()<until:
        if os.path.exists(res):
            time.sleep(0.1);return rdtxt(res)
        time.sleep(0.2)
    return 'No response from the radio (colour).\n'+color_info()
def color_info():
    t=rdtxt(AGENT_DIR+'/color.log') or '(none - the colour has not been changed since the restart)'
    saved=rdtxt(BASE+'/color.txt').strip() or 'fabryczny'
    return 'Saved colour: '+saved+'\nScreen colour - last entries:\n'+'\n'.join(t.strip().splitlines()[-8:])
# ---------------------------------------------------------------- wireless Android Auto region (patch by another author)
AA_KSEND=['/lge/app_ro/bin/ksend','-s','0x0000000000200000','-d','0x1000000000000000','-b',
          '0x01 0x90 0x04 0x0f 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00 0x00']
def sysinfo():
    c,o=br.run(['/bin/sh','/lge/app_ro/bin/disp_sysinfo.sh'],25);return o or ''
def aa_snapshot(folder,tag):
    """Read-only: what the radio itself reports (same scripts as the author's USB package) + ksend help."""
    out={}
    for name,argv in (('sysinfo',['/bin/sh','/lge/app_ro/bin/disp_sysinfo.sh']),('version',['/bin/sh','/lge/app_ro/bin/get_version_info.sh'])):
        c,o=br.run(argv,25);out[name]=o or '';br.wfile(os.path.join(folder,'%s_%s.txt'%(tag,name)),o or '(none, rc=%s)'%c,0o644)
    return out
def aa_folder(kind):
    usb=usb_target()
    if not usb:return None
    f=os.path.join(usb,'MIB3-TOOLBOX-AA-REGION',time.strftime('%Y%m%d-%H%M%S')+'-'+kind)
    os.makedirs(f);return f
def aa_read():
    f=aa_folder('ODCZYT')
    if not f:return 'Insert a USB stick (FAT32) and press again.'
    aa_snapshot(f,'teraz')
    c,o=br.run([AA_KSEND[0],'-h'],5);br.wfile(os.path.join(f,'ksend_help.txt'),o or '',0o644)
    os.system('sync')
    return 'Saved (nothing changed):\n%s'%f
def aa_region():
    if not os.path.isfile(AA_KSEND[0]):return 'ksend is missing in this radio - nothing was done.'
    f=aa_folder('AKTYWACJA')
    if not f:return 'Insert a USB stick (FAT32) - the radio state is backed up to it before the change. Nothing was changed.'
    before=aa_snapshot(f,'1_przed')
    br.wfile(BASE+'/aa_region_before.txt',before['sysinfo']+'\n'+before['version'])
    try:
        os.system('sync');chk=open(os.path.join(f,'1_przed_sysinfo.txt')).read()
        if chk!=(before['sysinfo'] or chk):raise IOError('verify')
    except Exception as e:return 'Could not save the backup to the USB stick (%r). Nothing was changed.'%e
    c,o=br.run(AA_KSEND,15);o=(o or '').strip()
    log('aa_region ksend rc=%s out=%r'%(c,o[:500]))
    br.wfile(os.path.join(f,'2_ksend.txt'),'command: %s\nrc: %s\nresponse:\n%s\n'%(' '.join(AA_KSEND),c,o),0o644)
    os.system('sync');time.sleep(1)
    after=aa_snapshot(f,'3_po')
    br.wfile(BASE+'/aa_region_after.txt',after['sysinfo']+'\n'+after['version'])
    b=set((before['sysinfo']+before['version']).splitlines())
    diff=[l.strip() for l in (after['sysinfo']+after['version']).splitlines() if l not in b and l.strip()][:8]
    br.wfile(os.path.join(f,'4_roznice.txt'),'\n'.join(diff) or 'no visible differences',0o644);os.system('sync')
    if c!=0:return 'ksend failed (%s) - not restarting.\nBackup: %s\n%s'%(c,f,o[-300:])
    reboot_later(8)
    return ('Region changed (ksend OK). Backup on the USB stick:\n%s\nRadio restart in 8 s...\nChanges: %s')%(f,'; '.join(diff) or 'none visible')
# ---------------------------------------------------------------- car data scanner (read-only, for the offroad page)
SCAN_SECONDS=600
def carscan_start():
    who=CSTATE['who']
    if who is None or not alive(who):who=find_hmi();CSTATE['who']=who
    if not who:return 'Cannot see the radio HMI - try again in a moment.'
    t=rdtxt(AGENT_DIR+'/carscan.log')
    lines=[l for l in t.splitlines() if 'scan start' in l or 'scan end' in l]
    if lines and 'scan start' in lines[-1] and CSTATE.get('scan')==(who['pid'],who['stamp']):return 'A scan is already running. Result: "Save scans to USB" button.'
    if not os.path.isdir(AGENT_DIR):os.mkdir(AGENT_DIR,0o700);own(AGENT_DIR,who,0o700)
    jar=AGENT_DIR+'/carscan.jar';shutil.copyfile(BASE+'/carscan.jar',jar);own(jar,who,0o600)
    log('carscan attach reply %r'%attach(who,jar,AGENT_DIR,SCAN_SECONDS));CSTATE['scan']=(who['pid'],who['stamp'])
    return 'Car data scan START (10 minutes, read-only - nothing is sent to the car).\nMeanwhile: start the engine, turn the steering wheel, switch the lights, engage reverse, drive a bit. Then "Save scans to USB".'
def uiscan_start():
    who=CSTATE['who']
    if who is None or not alive(who):who=find_hmi();CSTATE['who']=who
    if not who:return 'Cannot see the radio HMI - try again in a moment.'
    if not os.path.isdir(AGENT_DIR):os.mkdir(AGENT_DIR,0o700);own(AGENT_DIR,who,0o700)
    for f in glob.glob(AGENT_DIR+'/uiscan_*.txt'):
        try:os.unlink(f)
        except OSError:pass
    jar=AGENT_DIR+'/uiscan.jar';shutil.copyfile(BASE+'/uiscan.jar',jar);own(jar,who,0o600)
    log('uiscan attach reply %r'%attach(who,jar,AGENT_DIR,300))
    return 'Screen scanner START (5 minutes, read-only).\nLeave GEM and go through the screens: Vehicle > Driving data,\ntabs Selection / Sport (both pages with the arrows) / Settings,\nthen a few other screens. Finally "Save scans to USB".'
def carscan_save():
    files=[f for f in ('carscan_summary.txt','carscan_timeline.txt','carscan.log','uiscan.log') if os.path.isfile(AGENT_DIR+'/'+f)]
    files+=sorted(os.path.basename(p) for p in glob.glob(AGENT_DIR+'/uiscan_*.txt'))
    if not files:return 'No result - run the scanner first.'
    usb=usb_target()
    if not usb:return 'Insert a USB stick (FAT32) and press again.'
    dst=os.path.join(usb,'MIB3-TOOLBOX-CARSCAN',time.strftime('%Y%m%d-%H%M%S'));os.makedirs(dst)
    for f in files:shutil.copyfile(AGENT_DIR+'/'+f,os.path.join(dst,f))
    os.system('sync')
    head=rdtxt(AGENT_DIR+'/carscan_summary.txt').splitlines()[:3]
    return 'Saved to the USB stick:\n%s\n%s'%(dst,'\n'.join(head))
def car_color(kind):
    if kind=='probe':return color_request('carprobe')
    cc=rdtxt(BASE+'/color.txt').strip()
    rgb=cc.split()[0] if cc else '0356FF'
    return color_request('car '+rgb)
# ---------------------------------------------------------------- Offroad tab (prototype)
def offroad_attach(who):
    if not os.path.isdir(AGENT_DIR):os.mkdir(AGENT_DIR,0o700);own(AGENT_DIR,who,0o700)
    jar=AGENT_DIR+'/offroad.jar';shutil.copyfile(BASE+'/offroad.jar',jar);own(jar,who,0o600)
    log('offroad attach reply %r'%attach(who,jar,AGENT_DIR,0));CSTATE['offroad']=(who['pid'],who['stamp'])
def offroad_action(on):
    if not on:
        try:os.unlink(BASE+'/offroad_enabled')
        except OSError:pass
        return 'Offroad tab OFF - it disappears after a radio restart (Restart radio button).'
    br.wfile(BASE+'/offroad_enabled','1\n')
    who=CSTATE['who']
    if who is None or not alive(who):who=find_hmi();CSTATE['who']=who
    if not who:return 'Offroad tab ON - it appears after a radio restart.'
    if CSTATE.get('offroad')==(who['pid'],who['stamp']):return 'The Offroad tab is already running (Vehicle > Driving data, bottom bar).'
    offroad_attach(who)
    return 'Offroad tab ON (prototype).\nLeave GEM: Vehicle > Driving data - the bottom bar should show an "Offroad"\nbutton next to "Sport". Test result: Tools > Save logs.'
def offroad_icon(step):
    try:cur=int(rdtxt(BASE+'/offroad_icon.txt').strip())
    except Exception:cur=1059
    cur=max(1,cur+step)
    br.wfile(BASE+'/offroad_icon.txt','%d\n'%cur,0o644)
    return 'Offroad tab icon: no. %d\nThe change shows in Driving data after about 1 s (the tab must be on).\nSaved across restarts. Look for an icon that suits offroad and note its number.'%cur
def offroad_state():
    if not os.path.isfile(BASE+'/offroad_enabled'):return 'off'
    t=rdtxt(AGENT_DIR+'/offroad.log').strip().splitlines()
    return 'on'+(' - '+t[-1][13:][:60] if t else ' (not loaded yet)')
def handle(action):
    if action in ('offroad_on','offroad_off'):return offroad_action(action=='offroad_on')
    if action in ('offroad_icon_next','offroad_icon_prev'):return offroad_icon(1 if action=='offroad_icon_next' else -1)
    if action=='car_probe':return car_color('probe')
    if action=='car_send':return car_color('send')
    if action=='carscan':return carscan_start()
    if action=='uiscan':return uiscan_start()
    if action=='carscan_save':return carscan_save()
    if action=='aa_region':return aa_region()
    if action=='aa_read':return aa_read()
    if action=='color_info':return color_info()
    if action in COLORS:
        res=color_request(COLORS[action])
        if 'ERROR' not in res and 'No response' not in res and 'Cannot see' not in res:
            if action=='color_factory':
                try:os.unlink(BASE+'/color.txt')
                except OSError:pass
                res+='\nSaved: factory (no change after restart).'
            else:
                br.wfile(BASE+'/color.txt',COLORS[action]+'\n');res+='\nSaved - the colour comes back by itself after every radio start.'
        return res
    if action=='gps_on':
        if not os.path.isfile(GNSS+'/bridge.py'):return 'GPS bridge is not installed.'
        br.wfile(GNSS+'/enabled','1\n');br.wfile(GNSS+'/send','1\n')
        return 'GPS on USB ON - bridge %s.'%start_bridge()
    if action=='gps_off':
        try:os.unlink(GNSS+'/enabled')
        except OSError:pass
        br.run(['/bin/systemctl','stop','moi3-gnss-bridge'],15)
        return 'GPS on USB OFF. Navigation gets a position again only after switching it on.'
    if action in ('climate_on','climate_off'):
        if not os.path.isfile(CLIMATE+'/app/climate.jar'):return 'The climate mod is not installed.'
        on=action=='climate_on'
        with open(CLIMATE+'/enabled','w') as f:f.write('1\n' if on else '0\n')
        return 'Climate %s - takes effect after a radio restart (Restart radio button).'%('ON' if on else 'OFF')
    if action in ('sport_on','sport_off'):
        if not os.path.isfile(SPORT+'/enabled'):return 'Extended Sport Monitor is not installed.'
        on=action=='sport_on'
        with open(SPORT+'/enabled','w') as f:f.write('1\n' if on else '0\n')
        return 'Sport Monitor %s - takes effect after a radio restart (Restart radio button).'%('ON' if on else 'OFF')
    if action=='smartlink_off':
        if not os.path.isdir('/data/smartlink'):return 'CarPlay/AA (SmartLink) is not installed.'
        ok,msg=smartlink_run('remove')
        if ok:reboot_later();return 'CarPlay/AA REMOVED (factory CarPlay files restored). Radio restart in 5 s (if it does not happen - Restart radio button or hold the power button).'
        return 'CarPlay/AA was NOT removed - nothing was changed.\n'+msg
    if action in ('smartlink_on','smartlink_full'):
        variant='LITE' if action=='smartlink_on' else 'FULL'
        if os.path.isdir('/data/smartlink') and os.listdir('/data/smartlink'):
            return ('CarPlay/AA is already installed (%s).\nTo change the version: REMOVE first, then Restart radio, then INSTALL %s.'%(smartlink_version(),variant))
        if os.path.isdir('/run/smartlink') and os.listdir('/run/smartlink'):return 'After removal, restart the radio first (Restart radio button), then INSTALL.'
        usb=usb_install_root()
        if not usb:return "Installation needs a USB stick (FAT32) in the radio's USB port - insert any stick and press INSTALL again."
        ok,msg=smartlink_run('install' if action=='smartlink_on' else 'full',usb)
        if ok:reboot_later();return 'CarPlay/AA %s INSTALLED. Radio restart in 5 s (if it does not happen - hold the power button).'%variant
        return 'CarPlay/AA %s was NOT installed - nothing was changed.\n'%variant+msg
    if action=='gps_install':
        br.run(['/bin/systemctl','stop','moi3-gnss-bridge'],15)
        ok,msg=gnss_tool('install')
        if not ok:return 'GPS bridge was NOT installed: '+msg
        return 'GPS bridge INSTALLED (package version) and enabled - bridge %s.'%start_bridge()
    if action=='gps_remove':
        if not os.path.isdir(GNSS):return 'GPS bridge is not installed.'
        br.run(['/bin/systemctl','stop','moi3-gnss-bridge'],15)
        ok,msg=gnss_tool('remove')
        return ('GPS bridge REMOVED. Navigation returns to factory state after a restart.' if ok else 'GPS bridge was NOT removed: '+msg)
    if action in ('tyre_on','tyre_off'):
        if not os.path.isfile(TYRE+'/enabled'):return 'Tyre temperature is not installed.'
        on=action=='tyre_on'
        with open(TYRE+'/enabled','w') as f:f.write('1\n' if on else '0\n')
        return 'Tyre temperature %s - takes effect after a radio restart.'%('ON' if on else 'OFF')
    if action in BOOT_PKGS:
        mod=action.split('_')[0]
        name={'climate':'Climate','sport':'Sport Monitor','tyre':'Tyre temperature'}[mod]
        installing=action.endswith('install')
        base={'climate':CLIMATE+'/app/climate.jar','sport':SPORT+'/enabled','tyre':TYRE+'/enabled'}[mod]
        if installing and os.path.exists(base):return 'Mod "%s" is already installed.'%name
        if not installing and not os.path.exists(base):return 'Mod "%s" is not installed.'%name
        ok,msg=run_bootstrap(action)
        if ok:reboot_later();return 'Mod "%s" %s. Radio restart in 5 s...'%(name,'INSTALLED' if installing else 'REMOVED')
        return 'Mod "%s": the installer refused, nothing was changed.\n%s\n(details: Save mod logs to USB)'%(name,msg)
    if action in ('gps_test_nospeed','gps_test_off'):
        if not os.path.isdir(GNSS):return 'GPS bridge is not installed.'
        if action=='gps_test_off':
            try:os.unlink(GNSS+'/tune.json')
            except OSError:pass
            return 'GPS: test settings OFF (normal operation). Works immediately.'
        br.wfile(GNSS+'/tune.json',json.dumps(dict(zero_speed=True)))
        return 'GPS TEST: navigation gets position and heading but NO GPS speed. Works immediately (bridge 1.2.1+). Check while driving whether the map still runs ahead of the car.'
    if action=='logs':return collect_logs()
    if action=='safe_off':
        for p in (BASE+'/safemode',):
            try:os.unlink(p)
            except OSError:pass
        br.wfile(BASE+'/bootcount','0\n')
        return 'Safe mode off. Switch the mods on with their buttons (GPS / Climate / Sport Monitor / Tyre temperature) and restart the radio.'
    if action=='reboot':
        reboot_later(3)
        return 'Radio restart in 3 seconds...'
    return 'Unknown command: %s'%action
ACTIONS=tuple(COLORS)+('color_info','aa_region','aa_read','carscan','carscan_save','car_probe','car_send','uiscan','offroad_on','offroad_off','offroad_icon_next','offroad_icon_prev')+('tyre_on','tyre_off','tyre_install','tyre_remove','gps_test_nospeed','gps_test_off','gps_install','gps_remove','climate_install','climate_remove','sport_install','sport_remove','gps_on','gps_off','climate_on','climate_off','sport_on','sport_off','smartlink_on','smartlink_full','smartlink_off','logs','safe_off','reboot')
def prepare_dirs():
    for d,lab in ((REQ,b'*'),(VIEW,b'*')):
        if os.path.islink(d):raise ValueError('symlink '+d)
        if not os.path.isdir(d):os.mkdir(d)
        os.chmod(d,0o777 if d==REQ else 0o755);label(d,lab)
    for n in os.listdir(REQ):
        try:os.unlink(os.path.join(REQ,n))
        except OSError:pass
def ensure_agent_dir(who):
    if not os.path.isdir(AGENT_DIR):os.mkdir(AGENT_DIR,0o700)
    own(AGENT_DIR,who,0o700)
    os.chmod(BASE,0o711)
    if who['label']:br.setx(BASE,{b'security.SMACK64':who['label'].encode('ascii')})
def gemfix_attach(who):
    ensure_agent_dir(who)
    jar=AGENT_DIR+'/gemfix.jar';shutil.copyfile(BASE+'/gemfix.jar',jar);own(jar,who,0o600)
    log('gemfix attach reply %r'%attach(who,jar,AGENT_DIR,DURATION))
def startstop_attach(who):
    if not os.path.isfile(BASE+'/startstop_off.jar'):return
    ensure_agent_dir(who)
    jar=AGENT_DIR+'/startstop_off.jar';shutil.copyfile(BASE+'/startstop_off.jar',jar);own(jar,who,0o600)
    log('startstop_off attach reply %r'%attach(who,jar,AGENT_DIR,0))
def ptt_mode_attach(who):
    if not os.path.isfile(BASE+'/ptt_mode.jar'):return
    ensure_agent_dir(who)
    jar=AGENT_DIR+'/ptt_mode.jar';shutil.copyfile(BASE+'/ptt_mode.jar',jar);own(jar,who,0o600)
    log('ptt_mode attach reply %r'%attach(who,jar,AGENT_DIR,0))
def run():
    log('daemon start %s pid=%d'%(VERSION,os.getpid()))
    try:prepare_dirs()
    except Exception as e:log('dirs: %r'%e)
    try:
        if os.path.isdir(AGENT_DIR):shutil.rmtree(AGENT_DIR)
    except Exception as e:log('agent_dir clean: %r'%e)
    t0=br.mono_ms()/1000.0;who=None;attached=False;ss_attached=False;ptt_attached=False;counted=False;last_view=0;hmi_seen=None
    live_usb=None;live_seen=0;live_dumps=0;live_last=0
    while True:
        try:
            now=br.mono_ms()/1000.0
            if not attached and now-t0<600:
                if who is None or not alive(who):
                    who=find_hmi();hmi_seen=now if who else None;ss_attached=False;ptt_attached=False
                    if who:log('HMI found %r'%who)
                else:
                    if not ss_attached and now-hmi_seen>=20:
                        ss_attached=True
                        if os.path.isfile(BASE+'/startstop_off.jar') and not os.path.isfile(BASE+'/safemode'):
                            try:startstop_attach(who)
                            except Exception as e:log('startstop_off attach FAILED: %r'%e)
                    if not ptt_attached and now-hmi_seen>=20:
                        ptt_attached=True
                        if os.path.isfile(BASE+'/ptt_mode.jar') and not os.path.isfile(BASE+'/safemode'):
                            try:ptt_mode_attach(who)
                            except Exception as e:log('ptt_mode attach FAILED: %r'%e)
                    if now-hmi_seen>=60:
                        attached=True
                        if not counted:counted=True;br.wfile(BASE+'/bootcount','0\n');log('boot OK - boot counter reset')
                        try:gemfix_attach(who)
                        except Exception as e:log('gemfix attach FAILED: %r'%e)
                        if not ss_attached and os.path.isfile(BASE+'/startstop_off.jar') and not os.path.isfile(BASE+'/safemode'):
                            ss_attached=True
                            try:startstop_attach(who)
                            except Exception as e:log('startstop_off attach FAILED: %r'%e)
                        if not ptt_attached and os.path.isfile(BASE+'/ptt_mode.jar') and not os.path.isfile(BASE+'/safemode'):
                            ptt_attached=True
                            try:ptt_mode_attach(who)
                            except Exception as e:log('ptt_mode attach FAILED: %r'%e)
                        if os.path.isfile(BASE+'/offroad_enabled') and not os.path.isfile(BASE+'/safemode'):
                            try:offroad_attach(who)
                            except Exception as e:log('offroad attach FAILED: %r'%e)
                        cc=rdtxt(BASE+'/color.txt').strip()
                        if cc and cc in COLORS.values() and not os.path.isfile(BASE+'/safemode'):
                            try:log('color restore %s -> %r'%(cc,color_request(cc)[:200]))
                            except Exception as e:log('color restore FAILED: %r'%e)
            for n in sorted(os.listdir(REQ)):
                if n not in ACTIONS:
                    try:os.unlink(os.path.join(REQ,n))
                    except OSError:pass
                    continue
                try:res=handle(n)
                except Exception as e:res='Error: %r'%e
                log('request %s -> %s'%(n,res))
                put_view('result_%s.txt'%n,res);put_view('last.txt','%s  %s'%(time.strftime('%H:%M:%S'),res))
                try:os.unlink(os.path.join(REQ,n))
                except OSError:pass
            if now-last_view>=2:
                last_view=now;lv=gps_live()
                put_view('gps_line.txt',gps_line(lv));put_view('gps.txt',gps_view(lv));put_view('status.txt',status_view())
                try:
                    u=find_live_dump_usb()
                    if u!=live_usb:
                        live_usb=u;live_seen=now if u else 0;live_dumps=0;live_last=0
                    if live_usb and ((live_dumps==0 and now-live_seen>=35) or (live_dumps==1 and now-live_last>=70)):
                        live_dumps+=1;live_last=now
                        out=debug_dump(live_usb,prefix='CLUSTER-LIVE-',write_install_txt=False)
                        log('live_dump #%d %s -> %s'%(live_dumps,live_usb,out))
                except Exception as e:
                    log('live_dump: %r'%e)
            time.sleep(0.5)
        except Exception as e:
            log('loop: %r'%e);time.sleep(3)
# ---------------------------------------------------------------- GEM screen on /vw
def vw_rw(fn):
    c,o=br.run(['/bin/mount','-o','remount,rw','/vw'],30)
    if c!=0:raise ValueError('remount /vw rw failed: %r'%o)
    try:fn()
    finally:
        os.system('sync');br.run(['/bin/mount','-o','remount,ro','/vw'],30)
def esd_install(src,rep):
    def go():
        tmp=os.path.join(os.path.dirname(ESD),'.MIB3_Toolbox.tmp')
        shutil.copyfile(src,tmp);os.chmod(tmp,0o644);os.rename(tmp,ESD)
        for old in OLD_ESDS:                       # screen name of earlier versions
            if os.path.exists(old):os.unlink(old);rep.append('removed old '+old)
    vw_rw(go);rep.append('ESD=%s'%ESD)
def esd_remove(rep):
    present=[p for p in (ESD,)+OLD_ESDS if os.path.exists(p)]
    if present:
        def go():
            for p in present:os.unlink(p);rep.append('removed '+p)
        vw_rw(go)
# ---------------------------------------------------------------- USB modes
def _to_utf8(x):
    if x is None:return b''
    if isinstance(x,bytes):return x
    return x.encode('utf-8','replace')
def find_live_dump_usb():
    for l in rdtxt('/proc/mounts').splitlines():
        p=l.split()
        if len(p)>3 and p[2] in ('vfat','exfat','texfat','ntfs','fuseblk','msdos') and (p[1].startswith('/tmp/USB/') or p[1].startswith('/media/') or p[1].startswith('/run/media/')) and 'rw' in p[3].split(','):
            if os.path.isfile(os.path.join(p[1],'LIVE_DUMP')):
                return p[1]
    return None
def _fmt_mac(b):
    return ':'.join('%02x'%x for x in b)
def _capture_eth0_42800(out):
    import socket as _sock
    import struct as _st
    lines=[];raw_chunks=[];seen=0;skipped98=0;captured=0
    s=None
    try:
        s=_sock.socket(17,_sock.SOCK_RAW,_sock.htons(0x0003))
        s.bind(('eth0',0))
        s.settimeout(0.2)
        t0=time.time()
        while captured<10 and time.time()-t0<3.0:
            try:
                pkt=s.recv(2048)
            except _sock.timeout:
                continue
            if not pkt or len(pkt)<62:
                continue
            seen+=1
            ba=bytearray(pkt)
            dst_mac=_fmt_mac(ba[0:6]);src_mac=_fmt_mac(ba[6:12])
            et=(ba[12]<<8)|ba[13]
            l3=14;vlan_tci=None;pcp=None;vid=None
            if et==0x8100 and len(ba)>=66:
                vlan_tci=(ba[14]<<8)|ba[15]
                pcp=(vlan_tci>>13)&7;vid=vlan_tci&0x0fff
                et=(ba[16]<<8)|ba[17]
                l3=18
            if et!=0x86dd or len(ba)<l3+40+8+12:
                continue
            vtcfl=(ba[l3]<<24)|(ba[l3+1]<<16)|(ba[l3+2]<<8)|ba[l3+3]
            ipv6_tc=(vtcfl>>20)&0xff
            ipv6_fl=vtcfl&0xfffff
            nh=ba[l3+6];hop_limit=ba[l3+7]
            if nh!=17:
                continue
            l4=l3+40
            sport=(ba[l4]<<8)|ba[l4+1]
            dport=(ba[l4+2]<<8)|ba[l4+3]
            if dport!=42800:
                continue
            udp_len=(ba[l4+4]<<8)|ba[l4+5]
            rtp=l4+8
            rtp_pt=ba[rtp+1]&0x7f
            if rtp_pt==98:
                skipped98+=1
                continue
            if rtp_pt!=33:
                continue
            rtp_seq=(ba[rtp+2]<<8)|ba[rtp+3]
            rtp_ts=_st.unpack_from('>I',ba,rtp+4)[0]
            ssrc=_st.unpack_from('>I',ba,rtp+8)[0]
            try:
                src_ip=_sock.inet_ntop(_sock.AF_INET6,pkt[l3+8:l3+24])
                dst_ip=_sock.inet_ntop(_sock.AF_INET6,pkt[l3+24:l3+40])
            except Exception:
                src_ip=''.join('%02x'%x for x in ba[l3+8:l3+24])
                dst_ip=''.join('%02x'%x for x in ba[l3+24:l3+40])
            captured+=1
            raw_chunks.append(_st.pack('>H',len(ba))+bytes(ba))
            lines.append('pkt#%d len=%d dst_mac=%s src_mac=%s et=0x%04x vlan_tci=%s pcp=%s vid=%s tc=0x%02x fl=0x%05x hop=%d src=%s dst=%s sport=%d dport=%d udp_len=%d pt=%d seq=%d rtp_ts=%u ssrc=%u'%(
                captured,len(ba),dst_mac,src_mac,et,
                ('0x%04x'%vlan_tci) if vlan_tci is not None else 'none',
                str(pcp) if pcp is not None else 'none',
                str(vid) if vid is not None else 'none',
                ipv6_tc,ipv6_fl,hop_limit,src_ip,dst_ip,sport,dport,udp_len,rtp_pt,rtp_seq,rtp_ts,ssrc))
        lines.insert(0,'summary: seen=%d skipped_pt98=%d captured_pt33=%d'%(seen,skipped98,captured))
        br.wfile(os.path.join(out,'eth0_42800.txt'),('\n'.join(lines)+'\n').encode('utf-8'),0o644)
        written=1
        if raw_chunks:
            br.wfile(os.path.join(out,'eth0_42800.bin'),b''.join(raw_chunks),0o644)
            written+=1
        return written
    except Exception as e:
        br.wfile(os.path.join(out,'eth0_42800.txt'),('ERROR: %r (seen=%d skipped_pt98=%d captured=%d)\n'%(e,seen,skipped98,captured)).encode('utf-8'),0o644)
        return 1
    finally:
        if s is not None:
            try:s.close()
            except Exception:pass
def debug_dump(usb,prefix='CLUSTER-DEBUG-',write_install_txt=True):
    rep=['MOI3 Mod Center %s debug_dump'%VERSION]
    out=None
    try:
        base_out=os.path.join(usb,prefix+time.strftime('%Y%m%d-%H%M%S'))
        out=base_out;idx=1
        while os.path.exists(out):
            out='%s-%d'%(base_out,idx);idx+=1
        os.makedirs(out)
        n=0
        files=[
            BASE+'/modcenter.log',BASE+'/modcenter.log.1',BASE+'/bootcount',BASE+'/safemode',
            BASE+'/view/status.txt',BASE+'/view/last.txt',BASE+'/agent/gemfix.log',BASE+'/agent/startstop.log',BASE+'/agent/ptt_mode.log',
            '/dev/shm/mib3-cluster-mgr/manager.log','/dev/shm/mib3-cluster-mgr/manager.log.1',
            '/dev/shm/mib3-cluster-mgr/bootcount','/dev/shm/mib3-cluster-mgr/safemode',
            '/dev/shm/mib3-cluster-mgr/enabled','/dev/shm/mib3-cluster-mgr/view/status.txt',
            '/dev/shm/mib3-cluster-mgr/view/last.txt',
            '/tmp/kit/up.log','/tmp/mib3shim.log',
            '/dev/shm/pathb_daemon.log','/dev/shm/pathb_daemon.state','/dev/shm/pathb_daemon.pid',
            '/dev/shm/pathb_conn.state','/dev/shm/pathb_sender.log','/dev/shm/pathb_deliver.log',
            '/lge/app_rw/bt/prework_btapp.sh','/lge/app_rw/bt/btapp_boot.sh','/lge/app_rw/wlan/wlan_startup.sh',
        ]
        for f in files:
            try:
                if os.path.isfile(f) and not os.path.islink(f) and os.path.getsize(f)<4*1024*1024:
                    shutil.copyfile(f,os.path.join(out,f.strip('/').replace('/','_')));n+=1
            except Exception as e:
                rep.append('skip %s: %r'%(f,e))
        cmds=(
            ('sys_overview.txt',
             'id 2>&1; echo "--- attr ---"; cat /proc/self/attr/current 2>&1; echo ""; '
             'echo "--- uname ---"; uname -a 2>&1; echo "--- uptime ---"; uptime 2>&1; '
             'echo "--- mem ---"; free -m 2>&1; head -n 5 /proc/meminfo 2>&1; '
             'echo "--- storage ---"; df -h 2>&1; cat /proc/partitions 2>&1; '
             'echo "--- python/sh ---"; ls -la /usr/bin/python* /bin/sh 2>&1; '
             'echo "--- dirs ---"; ls -la /data/moi3-modcenter /data/moi3-modcenter/bin /data/moi3-modcenter/src/control /tmp/kit /dev/shm /dev/shm/mib3-cluster-mgr 2>&1; '
             'echo "--- pidof ---"; pidof carplay multi-screen-server mib3clusterstream mib3wheel 2>&1; '
             'echo "--- ps ---"; ps -ef 2>&1 | grep -iE "modcenter|cluster|carplay|pathb|mib3|btapp|multi-screen|speech|sds" | grep -v grep 2>&1',
             20),
            ('systemd_status.txt',
             'systemctl status moi3-modcenter moi3-cluster-manager btapp.service carplay.service --no-pager -l 2>&1; '
             'echo "--- list-units ---"; '
             'systemctl list-units --all "*moi3*" "*carplay*" "*btapp*" --no-pager 2>&1',
             20),
            ('journal_units.txt',
             'journalctl -b --no-pager -u moi3-modcenter -u moi3-cluster-manager -u btapp.service -u carplay.service -n 500 2>&1',
             25),
            ('journal_grep.txt',
             'journalctl -b --no-pager -n 20000 -o short-monotonic 2>&1 | grep -iE "moi3|cluster|mib3|prework_btapp|carplay|smack|denied" | tail -n 1000 2>&1',
             25),
            ('carplay_inspect.txt',
             'for p in $(pidof carplay 2>/dev/null); do '
             'echo "=== carplay pid=$p ==="; '
             'tr "\\0" " " < /proc/$p/cmdline 2>&1; echo ""; '
             'echo "attr:"; cat /proc/$p/attr/current 2>&1; echo ""; '
             'echo "maps:"; grep -iE "mib3|AirPlay|CarPlay|libdl|libc|libpthread" /proc/$p/maps 2>&1; '
             'done; '
             'echo "=== chsmack ==="; '
             'chsmack /lge/app_rw/bt/prework_btapp.sh /data/moi3-modcenter /data/moi3-modcenter/src/control/cluster_manager.py /dev/shm/mib3shim.so /tmp/mib3shim.log 2>&1',
             20),
            ('carplay_usb_diag.txt',
             'echo "=== dmesg filtered ==="; '
             '(dmesg -T 2>/dev/null || dmesg 2>&1) | grep -iE "usb|dwc3|xhci|hub|ncm|gadget|otg|role|vbus|over-current|disconnect|reset|iap|carplay|wlan|wlap|oom|killed|segfault" | tail -n 600 2>&1; '
             'echo "=== dmesg tail 200 ==="; '
             '(dmesg -T 2>/dev/null || dmesg 2>&1) | tail -n 200 2>&1; '
             'echo "=== journal carplay/usb/iap2/wlan ==="; '
             'journalctl -b --no-pager -n 30000 -o short-monotonic 2>&1 | grep -iE "iap2|mdns|ncm0|usb|dwc3|xhci|hub|gadget|smartlink|wlanmgr|wlap|hostapd|carplay|airplay|role|vbus|disconnect|reset|coredump|segfault|oom" | tail -n 1200 2>&1; '
             'echo "=== usb sysfs ==="; '
             'for d in /sys/bus/usb/devices/*; do [ -f "$d/idVendor" ] || continue; echo "$(basename "$d") vid=$(cat "$d/idVendor" 2>/dev/null) pid=$(cat "$d/idProduct" 2>/dev/null) spd=$(cat "$d/speed" 2>/dev/null) pwr=$(cat "$d/bMaxPower" 2>/dev/null) prod=$(cat "$d/product" 2>/dev/null)"; done 2>&1; '
             'echo "=== ncm0 & wlap ==="; '
             'ip -s link show dev ncm0 2>&1; ip addr show dev ncm0 2>&1; ip addr show dev wlap 2>&1; ip addr show dev wlap5 2>&1; '
             'echo "=== coredumps ==="; '
             'ls -lt /var/lib/nav/coredump/ 2>&1 | head -n 40; '
             'echo "=== proc etime ==="; '
             'ps -eo pid,ppid,etime,comm,args 2>&1 | grep -iE "carplay|iap2|mdns|smartlink|wlan|btapp|multi-screen|mib3|modcenter" | grep -v grep 2>&1',
             25),
            ('cluster_net.txt',
             'ls -la /sys/class/net/ 2>&1; '
             'echo "--- ip -6 addr ---"; ip -6 addr 2>&1; '
             'echo "--- route ---"; ip -6 route 2>&1; '
             'echo "--- dev ---"; cat /proc/net/dev 2>&1; '
             'echo "--- vlan ---"; cat /proc/net/vlan/config /proc/net/vlan/eth0.3 2>&1; '
             'echo "--- hop_limit ---"; cat /proc/sys/net/ipv6/conf/eth0.3/hop_limit /proc/sys/net/ipv6/conf/eth0/hop_limit 2>&1; '
             'echo "--- mss attr ---"; for p in $(pidof multi-screen-server mib3clusterstream 2>/dev/null); do echo -n "pid=$p "; cat /proc/$p/attr/current 2>&1; echo ""; done; '
             'echo "--- ip6tables 42800 ---"; ip6tables-save 2>&1 | grep -iE "42800|ff14::2:4|mangle|eth0\\.3" | head -n 60 2>&1; '
             'echo "--- mss strings ---"; strings /lge/app_ro/graphics/multi-display/multi-screen-server 2>&1 | grep -iE "eth0|ff14|42800|54321|ssrc|pid|1280|800|1024|480|720|kombi|pcp|priority|tclass|dscp|bitrate|profile|level|h264|avc" | head -n 150 2>&1',
             20),
        )
        for name,cmd,to in cmds:
            try:
                c,o=br.run(['/bin/sh','-c',cmd],to)
                rc=c if isinstance(c,int) else -1
                data=('rc=%d\n'%rc).encode('utf-8')+_to_utf8(o)+b'\n'
            except Exception as e:
                data=('ERROR: %r\n'%e).encode('utf-8')
            br.wfile(os.path.join(out,name),data,0o644);n+=1
        ctl=[]
        cm_py=BASE+'/src/control/cluster_manager.py'
        if os.path.isfile(cm_py):
            try:
                c,o=br.run(['/usr/bin/python2.7','-B',cm_py,'status'],15)
                ctl.append(('=== cluster_manager.py status (rc=%s) ===\n'%c).encode('utf-8')+_to_utf8(o))
            except Exception as e:
                ctl.append(('=== cluster_manager.py status ===\nERROR: %r'%e).encode('utf-8'))
        else:
            ctl.append(('=== cluster_manager.py status ===\nmissing: %s'%cm_py).encode('utf-8'))
        pb='/tmp/kit/pathbctl'
        if os.path.isfile(pb):
            try:
                c,o=br.run(['/bin/sh',pb,'status'],15)
                ctl.append(('=== pathbctl status (rc=%s) ===\n'%c).encode('utf-8')+_to_utf8(o))
            except Exception as e:
                ctl.append(('=== pathbctl status ===\nERROR: %r'%e).encode('utf-8'))
        else:
            ctl.append(('=== pathbctl status ===\nmissing: %s'%pb).encode('utf-8'))
        rsi_url='http://127.0.0.1:49600/displaymanagement/streamParameters'
        try:
            try:
                from urllib.request import urlopen
            except ImportError:
                from urllib2 import urlopen
            resp=urlopen(rsi_url,timeout=2)
            code=getattr(resp,'status',None)
            if code is None and hasattr(resp,'getcode'):code=resp.getcode()
            body=resp.read(4096)
            resp.close()
            ctl.append(('=== RSI %s ===\nstatus=%s\n'%(rsi_url,code)).encode('utf-8')+_to_utf8(body))
        except Exception as e:
            ctl.append(('=== RSI %s ===\nERROR: %r'%(rsi_url,e)).encode('utf-8'))
        for netf in ('/proc/net/udp','/proc/net/udp6'):
            try:
                if os.path.isfile(netf):
                    with open(netf,'rb') as fh:
                        lines=fh.read().splitlines()[:80]
                    ctl.append(('=== %s ===\n'%netf).encode('utf-8')+b'\n'.join(lines))
            except Exception as e:
                ctl.append(('=== %s ===\nERROR: %r'%(netf,e)).encode('utf-8'))
        br.wfile(os.path.join(out,'cluster_ctl.txt'),b'\n\n'.join(ctl)+b'\n',0o644);n+=1
        rsi_parts=[]
        for rurl in (
            'http://127.0.0.1:49600/displaymanagement',
            'http://127.0.0.1:49600/displaymanagement/displays',
            'http://127.0.0.1:49600/displaymanagement/renderingSurfaces',
            'http://127.0.0.1:49600/displaymanagement/streamParameters',
        ):
            try:
                try:
                    from urllib.request import urlopen as _urlopen
                except ImportError:
                    from urllib2 import urlopen as _urlopen
                resp=_urlopen(rurl,timeout=2)
                code=getattr(resp,'status',None)
                if code is None and hasattr(resp,'getcode'):code=resp.getcode()
                body=resp.read(32768)
                resp.close()
                rsi_parts.append(('=== %s ===\nstatus=%s\n'%(rurl,code)).encode('utf-8')+_to_utf8(body))
            except Exception as e:
                rsi_parts.append(('=== %s ===\nERROR: %r'%(rurl,e)).encode('utf-8'))
        br.wfile(os.path.join(out,'rsi_dump.txt'),b'\n\n'.join(rsi_parts)+b'\n',0o644);n+=1
        try:
            mux=None
            for cand in ('/tmp/kit/mib3clusterstream',BASE+'/bin/mib3clusterstream'):
                if os.path.isfile(cand):mux=cand;break
            if mux:
                pbin=os.path.join(out,'probe_42800.bin')
                c,o=br.run([mux,'--probe','--probe-video-only','--dst','ff14::2:4%eth0.3','--port','42800','--probe-secs','3','--probe-count','150','--out','file:'+pbin],10)
                rc=c if isinstance(c,int) else -1
                br.wfile(os.path.join(out,'probe_42800.log'),('mux=%s\nrc=%d\n'%(mux,rc)).encode('utf-8')+_to_utf8(o)+b'\n',0o644);n+=1
                if os.path.isfile(pbin):n+=1
            else:
                br.wfile(os.path.join(out,'probe_42800.log'),b'missing mib3clusterstream\n',0o644);n+=1
        except Exception as e:
            br.wfile(os.path.join(out,'probe_42800.log'),('ERROR: %r\n'%e).encode('utf-8'),0o644);n+=1
        n+=_capture_eth0_42800(out)
        os.system('sync')
        rep.append('OUT=%s'%out)
        rep.append('FILES=%d'%n)
        rep.append('RESULT=OK')
    except Exception as e:
        rep.append('RESULT=FAILED: %r'%e)
        out=None
    if write_install_txt:
        br.wfile(os.path.join(usb,'MODCENTER-INSTALL.txt'),'\n'.join(rep)+'\n',0o644)
    return out
def install(usb):
    if os.path.exists(os.path.join(usb,'DEBUG_DUMP')):
        return debug_dump(usb)
    rep=['MOI3 Mod Center %s install'%VERSION]
    try:
        if os.path.islink(BASE):raise ValueError('symlink at '+BASE)
        if not os.path.isdir(BASE):os.mkdir(BASE,0o711)
        src=os.path.join(usb,'modcenter')
        for n in ('modcenter.py','bridge.py','gemfix.jar','color.jar','carscan.jar','uiscan.jar','offroad.jar'):
            shutil.copyfile(os.path.join(src,n),BASE+'/.'+n+'.tmp');os.chmod(BASE+'/.'+n+'.tmp',0o600);os.rename(BASE+'/.'+n+'.tmp',BASE+'/'+n)
        sso=os.path.join(src,'startstop_off.jar')
        if os.path.isfile(sso) and not os.path.islink(sso):
            shutil.copyfile(sso,BASE+'/.startstop_off.jar.tmp');os.chmod(BASE+'/.startstop_off.jar.tmp',0o600);os.rename(BASE+'/.startstop_off.jar.tmp',BASE+'/startstop_off.jar')
            rep.append('startstop_off stored')
        try:os.unlink(BASE+'/startstop_probe.jar')
        except OSError:pass
        try:os.unlink(BASE+'/ptt_probe.jar')
        except OSError:pass
        pm=os.path.join(src,'ptt_mode.jar')
        if os.path.isfile(pm) and not os.path.islink(pm):
            shutil.copyfile(pm,BASE+'/.ptt_mode.jar.tmp');os.chmod(BASE+'/.ptt_mode.jar.tmp',0o600);os.rename(BASE+'/.ptt_mode.jar.tmp',BASE+'/ptt_mode.jar')
            rep.append('ptt_mode stored')
        else:
            try:os.unlink(BASE+'/ptt_mode.jar');rep.append('ptt_mode removed')
            except OSError:pass
        for n in SCRIPTS:
            shutil.copyfile(os.path.join(src,n),BASE+'/.'+n+'.tmp');os.chmod(BASE+'/.'+n+'.tmp',0o755);os.rename(BASE+'/.'+n+'.tmp',BASE+'/'+n)
        up=os.path.join(src,'up.sh')
        if os.path.isfile(up) and not os.path.islink(up):
            shutil.copyfile(up,BASE+'/.up.sh.tmp');os.chmod(BASE+'/.up.sh.tmp',0o755);os.rename(BASE+'/.up.sh.tmp',BASE+'/up.sh')
        for tree in ('bin','src'):
            tsrc=os.path.join(src,tree)
            if not os.path.isdir(tsrc):continue
            for root,dirs,files in os.walk(tsrc):
                dirs[:]=[d for d in dirs if not d.startswith('.') and d!='__pycache__']
                rel=os.path.relpath(root,src)
                dst=os.path.join(BASE,rel)
                if os.path.islink(dst):raise ValueError('symlink at '+dst)
                if not os.path.isdir(dst):os.makedirs(dst,0o755)
                for n in files:
                    if n.startswith('.') or n.endswith(('.pyc','.pyo')):continue
                    sp=os.path.join(root,n)
                    if not os.path.isfile(sp) or os.path.islink(sp):continue
                    tmp=os.path.join(dst,'.'+n+'.tmp')
                    mode=0o755 if (tree=='bin' or n.endswith('.sh') or n in ('pathbctl','cluster_manager.py')) else 0o644
                    shutil.copyfile(sp,tmp);os.chmod(tmp,mode);os.rename(tmp,os.path.join(dst,n))
        if os.path.isfile(BASE+'/up.sh') or os.path.isdir(BASE+'/bin') or os.path.isdir(BASE+'/src'):
            rep.append('cluster kit stored')
        st=os.path.join(usb,'modcenter-store')
        if os.path.isdir(st):
            for sub in ('gnss','climate','sport','tyre'):
                dst=STORE+'/'+sub
                if not os.path.isdir(dst):os.makedirs(dst,0o700)
                for n in os.listdir(os.path.join(st,sub)):
                    if not os.path.isfile(os.path.join(st,sub,n)) or n.startswith('.'):continue
                    shutil.copyfile(os.path.join(st,sub,n),dst+'/.'+n+'.tmp');os.chmod(dst+'/.'+n+'.tmp',0o600);os.rename(dst+'/.'+n+'.tmp',dst+'/'+n)
            rep.append('mod packages stored')
        sl=os.path.join(usb,'smartlink-store')
        if os.path.isdir(sl):
            if not os.path.isdir(SLDIR):os.mkdir(SLDIR,0o700)
            for n in ('install.pkg','remove.pkg','full.pkg'):
                shutil.copyfile(os.path.join(sl,n),SLDIR+'/.'+n+'.tmp');os.chmod(SLDIR+'/.'+n+'.tmp',0o600);os.rename(SLDIR+'/.'+n+'.tmp',SLDIR+'/'+n)
            rep.append('SmartLink packages stored')
        for d in (REQ,VIEW):
            if not os.path.isdir(d):os.mkdir(d)
        br.wfile(BASE+'/bootcount','0\n')
        if LANG=='en':br.wfile(BASE+'/lang.en','en\n')
        elif os.path.exists(BASE+'/lang.en'):os.unlink(BASE+'/lang.en')
        try:os.unlink(BASE+'/safemode')
        except OSError:pass
        hook=None
        for h in HOOKS:
            if os.path.isfile(h) and not os.path.islink(h) and br.rd(h,1<<20).count(b'# BEGIN MOI3-GNSS-BRIDGE\n')==1:hook=h;break
        if not hook:hook=br.pick_hook(rep)
        if not hook:raise ValueError('no suitable root boot script found')
        for h in HOOKS:                                  # only one copy of our block, in the chosen hook
            if h!=hook and os.path.isfile(h):
                raw=br.rd(h,1<<20);base=strip_block(raw)
                if base!=raw:
                    with br.AppRW():br.atomic_replace(h,base)
        raw=br.rd(hook,1<<20);new=with_block(raw)
        if new!=raw:
            with br.AppRW():br.atomic_replace(hook,new)
        rep.append('HOOK=%s'%hook)
        esd_install(os.path.join(src,'MIB3_Toolbox.esd'),rep)
        rep.append('RESULT=OK')
    except Exception as e:rep.append('RESULT=FAILED: %r'%e)
    br.wfile(os.path.join(usb,'MODCENTER-INSTALL.txt'),'\n'.join(rep)+'\n',0o644)
def remove(usb):
    rep=['MOI3 Mod Center removal']
    try:
        changed=[]
        for h in HOOKS:
            if os.path.isfile(h):
                raw=br.rd(h,1<<20);base=strip_block(raw)
                if base!=raw:
                    with br.AppRW():br.atomic_replace(h,base)
                    changed.append(h)
        esd_remove(rep)
        if os.path.isdir(BASE) and not os.path.islink(BASE):shutil.rmtree(BASE)
        rep.append('cleaned hooks: %s'%changed);rep.append('RESULT=OK - the mods themselves stay installed')
    except Exception as e:rep.append('RESULT=FAILED: %r'%e)
    br.wfile(os.path.join(usb,'MODCENTER-REMOVE.txt'),'\n'.join(rep)+'\n',0o644)
if __name__=='__main__':
    mode=sys.argv[1]
    if mode=='run':run()
    elif mode=='install':install(sys.argv[2])
    elif mode=='remove':remove(sys.argv[2])
