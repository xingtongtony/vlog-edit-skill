"""Unicode cmap coverage (TrueType/OpenType and first-face TTC), no extra packages."""
from pathlib import Path
import struct
from functools import lru_cache
def u16(b,p):return struct.unpack_from('>H',b,p)[0]
def u32(b,p):return struct.unpack_from('>I',b,p)[0]
@lru_cache(maxsize=64)
def glyphs(path):
 b=Path(path).read_bytes();base=u32(b,12) if b[:4]==b'ttcf' else 0
 n=u16(b,base+4);tables={b[base+12+16*i:base+16+16*i]:u32(b,base+20+16*i) for i in range(n)}
 c=tables[b'cmap'];ns=u16(b,c+2);out={}
 for i in range(ns):
  pl,en,off=struct.unpack_from('>HHI',b,c+4+8*i)
  if pl not in (0,3):continue
  p=c+off;fmt=u16(b,p)
  if fmt==12:
   for j in range(u32(b,p+12)):
    a,z,g=struct.unpack_from('>III',b,p+16+12*j)
    for v in range(a,z+1):
     if g+v-a:out[v]=g+v-a
  if fmt==4:
   nn=u16(b,p+6)//2;end=p+14;start=end+2*nn+2;delta=start+2*nn;ro=delta+2*nn
   for j in range(nn):
    a,z=u16(b,start+2*j),u16(b,end+2*j);de=u16(b,delta+2*j);r=u16(b,ro+2*j)
    for v in range(a,z+1):
     g=(v+de)&65535 if r==0 else u16(b,ro+2*j+r+2*(v-a))
     if r and g:g=(g+de)&65535
     if g:out[v]=g
 return out

def missing(path,text):
 return sorted({ch for ch in text if not ch.isspace() and ord(ch) not in glyphs(str(path))})
