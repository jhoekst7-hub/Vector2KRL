"""Local font discovery. No network or font installation."""
import os
from pathlib import Path
from functools import lru_cache

@lru_cache(maxsize=1)
def installed_fonts():
    roots=[];registered=[]
    if os.name=='nt':
        system=Path(os.environ.get('WINDIR',r'C:\Windows'))/'Fonts';roots.append(system)
        local=os.environ.get('LOCALAPPDATA')
        if local:roots.append(Path(local)/'Microsoft'/'Windows'/'Fonts')
        import winreg
        key_path=r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts'
        for hive in (winreg.HKEY_LOCAL_MACHINE,winreg.HKEY_CURRENT_USER):
            for view in (0,winreg.KEY_WOW64_64KEY,winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive,key_path,0,winreg.KEY_READ|view) as key:
                        i=0
                        while True:
                            try:_,value,_=winreg.EnumValue(key,i);i+=1
                            except OSError:break
                            if not isinstance(value,str):continue
                            path=Path(os.path.expandvars(value))
                            if path.is_absolute():registered.append(path)
                            else:
                                registered.extend(root/path for root in roots)
                except OSError:continue
    else:
        roots.extend([Path('/usr/share/fonts'),Path('/usr/local/share/fonts'),Path.home()/'.fonts',Path.home()/'.local/share/fonts'])
    candidates=list(registered)
    for root in roots:
        if not root.is_dir():continue
        try:candidates.extend(p for p in root.rglob('*') if p.suffix.lower() in ('.ttf','.otf'))
        except OSError:continue
    unique={}
    for p in candidates:
        try:
            if p.suffix.lower() not in ('.ttf','.otf') or not p.is_file():continue
            p=p.resolve();unique[os.path.normcase(str(p))]=p
        except OSError:continue
    return tuple(sorted(unique.values(),key=lambda p:str(p).lower()))

def refresh_fonts():
    installed_fonts.cache_clear()
    return installed_fonts()
