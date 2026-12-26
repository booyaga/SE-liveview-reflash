"""Survey all PNGs embedded in the LiveView firmware plus the two known-good test PNGs.
Read-only static analysis. Usage: python png_survey.py [-v]"""
import struct, sys, zlib, os, glob
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
IMG = sorted(glob.glob(os.path.join(ROOT, "firmware", "stock", "firmware_*_a.bin")))[-1]
BASE = 0x08003000
SIG = b"\x89PNG\r\n\x1a\n"

def parse(buf, off=0):
    """returns dict or None"""
    if buf[off:off+8] != SIG: return None
    p = off + 8; chunks = []; idat = b""; ihdr = None; plte = None; trns = None; crc_ok = True
    while True:
        if p + 8 > len(buf): return None
        ln, typ = struct.unpack_from(">I4s", buf, p)
        if ln > 0x100000: return None
        data = buf[p+8:p+8+ln]
        crc = struct.unpack_from(">I", buf, p+8+ln)[0]
        if zlib.crc32(typ + data) & 0xffffffff != crc: crc_ok = False
        chunks.append((typ.decode("latin1"), ln))
        if typ == b"IHDR": ihdr = struct.unpack(">IIBBBBB", data)
        elif typ == b"IDAT": idat += data
        elif typ == b"PLTE": plte = data
        elif typ == b"tRNS": trns = data
        p += 12 + ln
        if typ == b"IEND": break
    w, h, bd, ct, cm, fm, il = ihdr
    d = dict(off=off, size=p-off, w=w, h=h, bd=bd, ct=ct, cm=cm, fm=fm, il=il, chunks=chunks,
             crc_ok=crc_ok, cmf=idat[0], flg=idat[1], idat_len=len(idat), plte=plte, trns=trns)
    # deflate block types
    try:
        raw = zlib.decompress(idat)
        d["raw_len"] = len(raw)
        ch = {0:1, 2:3, 3:1, 4:2, 6:4}[ct]
        stride = (w*ch*bd + 7)//8 + 1
        d["stride"] = stride
        if il == 0 and len(raw) == stride*h:
            d["filters"] = sorted(set(raw[i*stride] for i in range(h)))
        else:
            d["filters"] = None
        d["adler_ok"] = True
    except Exception as e:
        d["raw_len"] = -1; d["filters"] = None; d["err"] = str(e)
    d["blocks"] = block_types(idat[2:])
    d["idat"] = idat
    return d

class BR:
    def __init__(s, b): s.b=b; s.pos=0
    def bit(s):
        v=(s.b[s.pos>>3]>>(s.pos&7))&1; s.pos+=1; return v
    def bits(s,n):
        v=0
        for i in range(n): v|=s.bit()<<i
        return v

def build(lens):
    # canonical huffman -> dict (len,code)->sym
    maxl=max(lens) if lens else 0
    bl=[0]*(maxl+1)
    for l in lens:
        if l: bl[l]+=1
    code=0; nxt=[0]*(maxl+2)
    for b in range(1,maxl+1):
        code=(code+bl[b-1] if b>1 else 0)<<1 if b>1 else 0
        nxt[b]=code
    # redo properly
    code=0; bl0=bl[:]; bl0[0]=0; nxt=[0]*(maxl+2)
    for b in range(1,maxl+1):
        code=(code+bl0[b-1])<<1; nxt[b]=code
    t={}
    for s,l in enumerate(lens):
        if l: t[(l,nxt[l])]=s; nxt[l]+=1
    return t
def dec(br,t):
    c=0;l=0
    while True:
        c=(c<<1)|br.bit(); l+=1
        if (l,c) in t: return t[(l,c)]
        if l>16: raise ValueError("bad code")
LB=[3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258]
LE=[0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0]
DB=[1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577]
DE=[0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13]
def block_types(d):
    """returns (list of btype, max distance used)"""
    try:
        br=BR(d); out=[]; maxd=0; n=0
        while True:
            fin=br.bit(); bt=br.bits(2); out.append(bt)
            if bt==0:
                br.pos=(br.pos+7)&~7; ln=br.bits(16); br.bits(16); br.pos+=8*ln; n+=ln
            else:
                if bt==1:
                    lt=build([8]*144+[9]*112+[7]*24+[8]*8); dt=build([5]*30)
                else:
                    hl=br.bits(5)+257; hd=br.bits(5)+1; hc=br.bits(4)+4
                    order=[16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15]
                    cl=[0]*19
                    for i in range(hc): cl[order[i]]=br.bits(3)
                    ct=build(cl); lens=[]
                    while len(lens)<hl+hd:
                        s=dec(br,ct)
                        if s<16: lens.append(s)
                        elif s==16: lens+= [lens[-1]]*(3+br.bits(2))
                        elif s==17: lens+= [0]*(3+br.bits(3))
                        else: lens+= [0]*(11+br.bits(7))
                    lt=build(lens[:hl]); dt=build(lens[hl:hl+hd])
                while True:
                    s=dec(br,lt)
                    if s<256: n+=1
                    elif s==256: break
                    else:
                        s-=257; l=LB[s]+br.bits(LE[s]); ds=dec(br,dt); dist=DB[ds]+br.bits(DE[ds])
                        maxd=max(maxd,dist); n+=l
            if fin: break
        return out, maxd
    except Exception as e:
        return ["ERR "+str(e)], -1

def show(name, d, verbose=False):
    bl, maxd = d["blocks"]
    anc = [c for c,_ in d["chunks"] if c not in ("IHDR","IDAT","IEND","PLTE")]
    nidat = sum(1 for c,_ in d["chunks"] if c=="IDAT")
    print(f"{name:12s} {d['size']:5d}B {d['w']:3d}x{d['h']:<3d} bd={d['bd']} ct={d['ct']} il={d['il']} "
          f"CMF/FLG={d['cmf']:02x}{d['flg']:02x} idat={nidat}x/{d['idat_len']} raw={d['raw_len']} "
          f"blk={''.join(map(str,bl))} maxdist={maxd} filt={d['filters']} crc={'ok' if d['crc_ok'] else 'BAD'} "
          f"plte={len(d['plte'])//3 if d['plte'] else 0} anc={','.join(anc)}")
    if verbose: print("     chunks:", d["chunks"])

if __name__ == "__main__":
    v = "-v" in sys.argv
    fw = open(IMG, "rb").read()
    res = []
    p = fw.find(SIG)
    while p >= 0:
        d = parse(fw, p)
        if d: res.append(d); show(f"{BASE+p:08x}", d, v)
        else: print(f"{BASE+p:08x} unparsable")
        p = fw.find(SIG, p+1)
    print(len(res), "embedded PNGs")
    for f in sys.argv[1:]:
        if f == "-v": continue
        b = open(f, "rb").read(); d = parse(b)
        show(os.path.basename(f)[:12], d, v)
