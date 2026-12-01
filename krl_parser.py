"""Small dependency-free KRL path preview and playback widget.

This is a path simulator, not a controller emulator.  It deliberately uses
only the text of a KRL program and supports the inline motion syntax emitted
by Vector2KRL: PTP/LIN/CIRC, CP spline blocks with SPL/SLIN/SCIRC segments, Cartesian
E6POS literals, $VEL.CP assignments and simple REAL variables.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

Point3 = Tuple[float, float, float]
_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_FIELD = re.compile(r"\b([XYZABC])\s+(" + _NUM + r")", re.I)
_VAR = re.compile(r"^\s*(?:DECL\s+REAL\s+)?([A-Z_]\w*)\s*=\s*(" + _NUM + r")", re.I)
_CP = re.compile(r"\$VEL\.CP\s*=\s*([A-Z_]\w*|" + _NUM + r")", re.I)

@dataclass
class KrlSample:
    xyz: Point3
    kind: str
    source_line: int
    speed_mm_s: float
    distance_mm: float = 0.0
    time_s: float = 0.0
    instruction_index: int = 0
    progress: float = 0.0
    purpose: str = "UNKNOWN"
    approximated: bool = False

@dataclass
class KrlSimulation:
    samples: List[KrlSample] = field(default_factory=list)
    instructions: int = 0
    warnings: List[str] = field(default_factory=list)
    @property
    def distance_mm(self): return sum(s.distance_mm for s in self.samples)
    @property
    def duration_s(self): return sum(s.time_s for s in self.samples)
    @property
    def bounds(self):
        if not self.samples:return (0,0,0,0,0,0)
        xs=[s.xyz[0] for s in self.samples];ys=[s.xyz[1] for s in self.samples];zs=[s.xyz[2] for s in self.samples]
        return min(xs),min(ys),min(zs),max(xs),max(ys),max(zs)

@dataclass
class _Motion:
    kind: str
    target: Point3
    source_line: int
    speed_mm_s: float
    purpose: str
    blend: str = ""
    auxiliary: Optional[Point3] = None
    spline_points: List[Tuple[Point3,int,str]] = field(default_factory=list)
    spline_segments: List["_Motion"] = field(default_factory=list)

_APO_CDIS=re.compile(r"\$APO\.CDIS\s*=\s*([A-Z_]\w*|"+_NUM+r")",re.I)
_ADVANCE=re.compile(r"\$ADVANCE\s*=\s*([A-Z_]\w*|"+_NUM+r")",re.I)

def _pose(literal:str)->Optional[Point3]:
    values={k.upper():float(v) for k,v in _FIELD.findall(literal)}
    return (values["X"],values["Y"],values["Z"]) if all(k in values for k in "XYZ") else None

def _literals(line:str)->List[str]:return re.findall(r"\{[^{}]+\}",line)
def _value(token:str,variables:Dict[str,float])->Optional[float]:
    try:return float(token)
    except ValueError:return variables.get(token.upper())
def _interp_line(a:Point3,b:Point3,step:float)->List[Point3]:
    d=math.dist(a,b);n=max(1,int(math.ceil(d/max(step,0.05))))
    return [tuple(a[j]+(b[j]-a[j])*i/n for j in range(3)) for i in range(1,n+1)]
def _circle3(a:Point3,m:Point3,b:Point3,step:float)->Optional[List[Point3]]:
    ax,ay,az=a;u=tuple(m[i]-a[i] for i in range(3));v=tuple(b[i]-a[i] for i in range(3));un=math.sqrt(sum(x*x for x in u))
    if un<1e-9:return None
    e1=tuple(x/un for x in u);proj=sum(v[i]*e1[i] for i in range(3));w=tuple(v[i]-proj*e1[i] for i in range(3));wn=math.sqrt(sum(x*x for x in w))
    if wn<1e-9:return None
    e2=tuple(x/wn for x in w);mx,my=un,0.;bx,by=proj,wn;det=2*(mx*by-my*bx)
    if abs(det)<1e-12:return None
    cx=((mx*mx+my*my)*by-(bx*bx+by*by)*my)/det;cy=(mx*(bx*bx+by*by)-bx*(mx*mx+my*my))/det;r=math.hypot(cx,cy)
    ang=lambda x,y:math.atan2(y-cy,x-cx);a0=ang(0,0);am=ang(mx,my);a1=ang(bx,by);ccw=lambda x,y:(y-x)%(2*math.pi);sweep=ccw(a0,a1)
    if ccw(a0,am)>sweep:sweep-=2*math.pi
    n=max(2,int(math.ceil(abs(sweep)*r/max(step,0.05))));out=[]
    for i in range(1,n+1):
        q=a0+sweep*i/n;px=cx+r*math.cos(q);py=cy+r*math.sin(q)
        out.append(tuple(a[j]+px*e1[j]+py*e2[j] for j in range(3)))
    out[-1]=b;return out

def _catmull_rom(points:Sequence[Point3],step:float)->List[Point3]:
    """Interpolating cubic spline through KRL SPL targets, using endpoint clamping."""
    if len(points)<2:return []
    out=[]
    for i in range(len(points)-1):
        p0=points[max(0,i-1)];p1=points[i];p2=points[i+1];p3=points[min(len(points)-1,i+2)]
        chord=math.dist(p1,p2);n=max(2,int(math.ceil(chord/max(step,0.05))))
        for j in range(1,n+1):
            t=j/n;t2=t*t;t3=t2*t
            q=tuple(0.5*((2*p1[k])+(-p0[k]+p2[k])*t+(2*p0[k]-5*p1[k]+4*p2[k]-p3[k])*t2+(-p0[k]+3*p1[k]-3*p2[k]+p3[k])*t3) for k in range(3))
            out.append(q)
    out[-1]=points[-1];return out

def _purpose(raw:str)->str:
    c=raw.partition(';')[2].lower()
    if 'tool change' in c:return 'TOOL_CHANGE'
    if 'home' in c:return 'HOME'
    if 'plunge' in c or 'touchdown' in c:return 'PLUNGE'
    if 'retract' in c or 'raise off' in c:return 'RETRACT'
    if 'travel' in c or 'standoff' in c:return 'TRAVEL'
    if 'fitted' in c or 'draw' in c:return 'DRAW'
    return 'UNKNOWN'

def _parse_motions(text:str,ptp_speed:float)->Tuple[List[_Motion],float,int,List[str]]:
    variables={};speed=100.;apo=0.;advance=3;motions=[];warnings=[];spline=None
    for no,raw in enumerate(text.splitlines(),1):
        line=raw.split(';',1)[0].strip()
        if not line:continue
        mv=_VAR.match(line)
        if mv:variables[mv.group(1).upper()]=float(mv.group(2))
        for rx,name in ((_CP,'speed'),(_APO_CDIS,'apo'),(_ADVANCE,'advance')):
            hit=rx.search(line)
            if hit:
                val=_value(hit.group(1),variables)
                if val is not None:
                    if name=='speed':speed=max(.1,val*1000.)
                    elif name=='apo':apo=max(0.,val)
                    else:advance=max(0,int(val))
        upper=line.upper()
        if re.match(r'^SPLINE(?:\s|$)',upper):
            if spline is not None:
                warnings.append(f'Line {no}: nested SPLINE block ignored')
            else:spline=[]
            continue
        if upper in ('ENDSPLINE','ENDPLINE'):
            if spline is None:
                warnings.append(f'Line {no}: unmatched {upper} ignored')
            elif spline:
                motions.append(_Motion('SPLINE_BLOCK',spline[-1].target,no,speed,
                                       'DRAW',spline_segments=list(spline)))
            else:warnings.append(f'Line {no}: empty SPLINE block ignored')
            spline=None;continue
        if spline is not None:
            kind=next((k for k in ('SCIRC','SLIN','SPL')
                       if upper.startswith(k+' ')),None)
            if kind is None:
                warnings.append(f'Line {no}: unsupported instruction inside SPLINE block ignored')
                continue
            poses=[p for p in (_pose(x) for x in _literals(line)) if p]
            if not poses:
                warnings.append(f'Line {no}: {kind} segment has no Cartesian target')
                continue
            if kind=='SCIRC' and len(poses)<2:
                warnings.append(f'Line {no}: SCIRC segment requires auxiliary and end points')
                continue
            spline.append(_Motion(kind,poses[-1],no,speed,_purpose(raw),
                                  auxiliary=poses[-2] if kind=='SCIRC' else None))
            continue
        kind=next((k for k in ('PTP','LIN','CIRC','SLIN','SCIRC')
                    if upper.startswith(k+' ')),None)
        if not kind:continue
        poses=[p for p in (_pose(x) for x in _literals(line)) if p]
        if not poses:
            warnings.append(f'Line {no}: {kind} target is not an inline Cartesian pose; motion omitted from preview')
            continue
        blend='C_DIS' if re.search(r'\bC_DIS\b',upper) else 'C_PTP' if re.search(r'\bC_PTP\b',upper) else ''
        if kind in ('CIRC','SCIRC') and len(poses)<2:
            warnings.append(f'Line {no}: {kind} motion requires auxiliary and end points')
            continue
        motions.append(_Motion(kind,poses[-1],no,ptp_speed if kind=='PTP' else speed,
            _purpose(raw),blend,poses[-2] if kind in ('CIRC','SCIRC') else None))
    if spline is not None:warnings.append('Unclosed SPLINE block ignored')
    return motions,apo,advance,warnings

def _trim_end(path:List[Point3],distance:float)->Tuple[List[Point3],Point3]:
    if not path:return path,(0,0,0)
    remaining=distance;i=len(path)-1
    while i>0:
        d=math.dist(path[i-1],path[i])
        if d>=remaining and d>1e-12:
            t=(d-remaining)/d;q=tuple(path[i-1][k]+(path[i][k]-path[i-1][k])*t for k in range(3));return path[:i]+[q],q
        remaining-=d;i-=1
    return [path[0]],path[0]
def _trim_start(path:List[Point3],distance:float)->Tuple[List[Point3],Point3]:
    rev,q=_trim_end(list(reversed(path)),distance);return list(reversed(rev)),q

def _quadratic(a:Point3,c:Point3,b:Point3,step:float)->List[Point3]:
    length=math.dist(a,c)+math.dist(c,b);n=max(3,int(math.ceil(length/max(step,.05))));return [tuple((1-t)**2*a[k]+2*(1-t)*t*c[k]+t*t*b[k] for k in range(3)) for t in (i/n for i in range(1,n+1))]

def parse_krl(text:str,sample_step_mm:float=1.0,ptp_speed_mm_s:float=250.0)->KrlSimulation:
    """Preview emitted KRL; CP spline segments use an approximate curve model."""
    sim=KrlSimulation();motions,apo,advance,warnings=_parse_motions(text,ptp_speed_mm_s);sim.warnings.extend(warnings)
    if not motions:sim.warnings.append('No supported Cartesian PTP, LIN, CIRC, SLIN, SCIRC or SPL instructions were found.');return sim
    raw=[];cur=None;instruction=0;has_spl_segment=False

    def append_motion(m):
        nonlocal cur,instruction
        instruction+=1
        if cur is None:
            cur=m.target;raw.append(([cur],m,instruction));return
        if m.kind in ('CIRC','SCIRC') and m.auxiliary:
            path=[cur]+(_circle3(cur,m.auxiliary,m.target,sample_step_mm) or
                        _interp_line(cur,m.target,sample_step_mm))
        else:path=[cur]+_interp_line(cur,m.target,sample_step_mm)
        raw.append((path,m,instruction));cur=m.target

    for motion in motions:
        if motion.kind!='SPLINE_BLOCK':
            append_motion(motion);continue
        segments=motion.spline_segments
        si=0
        while si<len(segments):
            segment=segments[si]
            if segment.kind=='SPL':
                has_spl_segment=True
                end=si+1
                while end<len(segments) and segments[end].kind=='SPL':end+=1
                run=segments[si:end]
                instruction+=len(run)
                if cur is None:
                    sim.warnings.append('Spline block start point is unknown; preview begins at its first target.')
                    cur=run[0].target;raw.append(([cur],run[0],instruction))
                else:
                    targets=[part.target for part in run]
                    path=[cur]+_catmull_rom([cur]+targets,sample_step_mm)
                    raw.append((path,run[0],instruction));cur=targets[-1]
                si=end;continue
            append_motion(segment);si+=1
    if has_spl_segment:
        sim.warnings.append('SPL preview uses Catmull-Rom approximation; the KUKA controller may produce a different path.')
    # Apply KRL-style endpoint approximation from code tokens only. The exact
    # controller polynomial is proprietary/controller-dependent; this bounded
    # quadratic model uses the programmed $APO.CDIS or a geometric C_PTP trim.
    for i in range(len(raw)-1):
        path,m,index=raw[i];next_path,nm,nindex=raw[i+1]
        eligible=advance>0 and m.blend and len(path)>1 and len(next_path)>1 and m.kind!='SPL' and nm.kind!='SPL'
        if eligible:
            prev_len=sum(math.dist(a,b) for a,b in zip(path,path[1:]));next_len=sum(math.dist(a,b) for a,b in zip(next_path,next_path[1:]))
            requested=apo if m.blend=='C_DIS' else min(prev_len,next_len)*.15
            trim=min(requested,prev_len*.45,next_len*.45)
            if trim>1e-6:
                left,a=_trim_end(path,trim);right,b=_trim_start(next_path,trim);corner=path[-1];blend=_quadratic(a,corner,b,sample_step_mm)
                raw[i]=(left+blend,m,index);raw[i+1]=(right,nm,nindex)
                for j in range(len(left),len(left)+len(blend)):pass
    sim.instructions=instruction;previous=None
    for path,m,index in raw:
        for j,p in enumerate(path if previous is None else path[1:],1):
            d=0. if previous is None else math.dist(previous,p);approx=(m.blend!='' and p!=m.target)
            sim.samples.append(KrlSample(p,m.kind,m.source_line,m.speed_mm_s,d,d/max(m.speed_mm_s,.1),index,j/max(1,len(path)-1),m.purpose,approx));previous=p
    return sim

