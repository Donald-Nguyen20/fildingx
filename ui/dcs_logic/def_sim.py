# -*- coding: utf-8 -*-
"""Bo MO PHONG KHOI TRAM chay THANG tren than lenh goc trong TAG_MCR.DEF
(nguon chuan cua phan mem T-Designer - chinh la thu nap xuong controller).

Thay cho mo hinh chep tay macro_analog.json (mo hinh do bi sai o cho chuyen mach
Auto: no lay thang CHAN MV ngoai lam dau ra, trong khi logic that dung chuyen mach
de chon DAU VAO cho bo tich phan, con dau ra LUON la bo tich phan).

Ngu nghia tap lenh (da kiem chung tren 820E):
  A/OR a,b..  : gop vao thanh ghi tich luy (acc); '-x' = NOT x
  OUT z       : z = acc, va KET THUC dieu kien (lenh FMV1 ngay sau chay vo dieu kien)
  FMV1 s,d    : neu acc dung (hoac khong con dieu kien) thi d = s  -> chuyen mach
  MV1  s,d    : d = s
  F+ F- F* F/ : phep toan so thuc, ket qua vao toan hang cuoi
  FUL x,h,y   : y = min(x,h)      FLL x,l,y : y = max(x,l)
  FITG x,en,TI,y : neu en=1 thi y += x * (dt / TI)   (TI thuong = chu ky quet -> y += x)
  TON  T,w,q  : q=1 khi acc giu 1 lien tuc >= T giay; w = so giay da dem
  TONL m,T,w1,w2,q : nhu TON nhung T tinh bang PHUT (w2=phut tron, w1=giay le)
  CFB x,y / CBF x,y : doi qua lai giua o so nguyen va o so thuc (o day = chep)
  LH   z      : chot tu giu - z = acc (than lenh goc tu viet vong hoi tiep)
  AR/XOR/...  : cac lenh phu tro (xu ly toi thieu, khong lam dut mach)
Toan hang:
  CNT_IN n(n)/CNT_OUT n(n) : chan vao/ra thu n     PRM_n : tham so (PARAMNO = n+1)
  OPS_IN/OPS_OUT/OS_*      : lenh & hien thi tu tram van hanh
  Dw/Rw/Rf                 : thanh ghi trung gian   Ftime : chu ky quet (ms)
"""
from __future__ import annotations
import re

from . import macro_def as MD

_CACHE = {}
_CACHE_GEN = -1          # the he cua macro_def luc dung cache nay

# Cho phep lay than lenh tu TODEN.DEF khi TAG_MCR.DEF khong co ten do.
# MAC DINH TAT: bat len la doi hanh vi cua ~152.000 khoi (79% du an) dang chay mo hinh
# chep tay sang chay than lenh goc. Bo doi chieu (tang B) bat co no de do do lech
# truoc khi quyet dinh lat cong tac nay thanh mac dinh.
USE_TODEN = False

# Noi day ca chan hang de trong ten hoac TRUNG ten, bang khoa "#<so chan>"
# (xem macro_def.pin_wire_keys).
# Tach rieng khoi USE_TODEN de do duoc anh huong cua tung thay doi mot, nhung tren
# thuc te hai co phai bat cung nhau: than lenh TODEN tro toi chan bang so, ma phan lon
# chan VAO cua ho khoi do khong co ten trong macro_pins.json.
PIN_BY_NO = False

# Toan hang kieu TODEN.DEF: <kieu><4 chu so>, kem duoi chu thich tuy y (' F', '-12').
# Chi khop dung 1 chu cai + 4 chu so, nen KHONG dinh toi thanh ghi noi Dw001/Rw001/
# Rf001/Rs001 (2 chu cai + 3 chu so). Da kiem: 145 than lenh trong TAG_MCR.DEF khong
# co lay mot token dang nay, nen bo giai ma khong the lam sai duong chay hien tai.
_TOK_TODEN = re.compile(r"^([DXR])(\d{4})(?:[\s-].*)?$")
_HEX = re.compile(r"^[0-9A-F]+H$")


def _bodies():
    """{symbol: [dong lenh]} - than lenh goc, gop tu CA 6 thu muc TYPE_*.

    Truoc day chi doc thu muc khop dau tien (TYPE_A_CPUW01) nen 2.120 khoi cua du an
    khong co than lenh goc: 82FD DDL1 (1.898 khoi) va 82FE DALM1 (222) chi nam trong
    TYPE_B_CPUX01. Chung phai rot xuong mo hinh chep tay, hoac bi bo han khoi mo phong
    dong neu khong co mo hinh nao."""
    return MD.merged_tag_bodies()


def instrs_for(code):
    """[(lenh,[toan hang])] cua 1 macrocode, hoac None neu khong co than logic."""
    global _CACHE_GEN
    code = (code or "").upper()
    # Doi loai CPU -> than lenh co the khac -> cache cu khong con dung.
    if _CACHE_GEN != (MD._GEN, USE_TODEN):
        _CACHE.clear()
        _CACHE_GEN = (MD._GEN, USE_TODEN)
    if code in _CACHE:
        return _CACHE[code]
    sym = MD.symbol_of(code)
    body = MD.body_of(sym) if sym else None
    if body is None and USE_TODEN and sym:
        body = MD.body_of(sym, toden=True)
    out = MD.parse_body(body) if body else None
    _CACHE[code] = out
    return out


def has_def(code):
    return bool(instrs_for(code))


# tap lenh DA CAI DAT trong DefSim.step()
SUPPORTED = {
    "A", "OR", "OUT", "FMV1", "MV1", "F+", "F-", "F*", "F/", "FABS", "FNEG",
    "FUL", "FLL", "FITG", "TON", "TONL", "XOR", "CFB", "CBF", "AR", "SET", "CL",
    "FCP+", "FCP-", "FDLM", "FDT", "LH", "FMED", "FRCL",
}


def unsupported_ops(code):
    """Cac lenh trong than logic ma engine CHUA cai dat (rong = mo phong duoc day du)."""
    ins = instrs_for(code)
    if not ins:
        return None
    return sorted({op for op, _o in ins} - SUPPORTED)


def can_simulate(code):
    """True neu khoi co than logic goc VA moi lenh deu da duoc cai dat."""
    u = unsupported_ops(code)
    return u is not None and not u


# Vi tri toan hang mang SO THUC cua tung lenh. Cac vi tri KHONG ke o day la bit (cho
# phep / ket qua) hoac khong dung den. Khong the doan tu ten chan: 'DLT MV' va 'Auto'
# deu la chan vao cua 820D, cai la so, cai la 0/1 - chi than lenh moi noi duoc.
_SO_O = {
    "F+": (0, 1, 2), "F-": (0, 1, 2), "F*": (0, 1, 2), "F/": (0, 1, 2),
    "FABS": (0, 1), "FNEG": (0, 1), "FMV1": (0, 1),
    "FUL": (0, 1, 2), "FLL": (0, 1, 2),
    "FITG": (0, 2, 3),                          # 1 = bit cho phep
    "FCP+": (0, 1, 2), "FCP-": (0, 1, 2),       # 3 = bit ket qua
    "FDLM": (0, 2, 3, 4),                       # 1 = bit cho phep
    "FDT": (0, 2, 4),                           # 1 = bit cho phep
    "TON": (0, 1), "TONL": (0, 1, 2, 3),        # toan hang cuoi = bit ra
    "CFB": (0, 1), "CBF": (0, 1),               # doi qua lai so thuc <-> so nguyen
    "FMED": (0, 1, 2, 3), "FRCL": (0,),         # chon tri giua / xoa thanh ghi ve 0
}
# Chan dat NGUONG CHAN: de 0 la chan het duong ra. MV-POS co HL-MV lam tran, LL-MV lam
# san; ca hai nghi o 0 thi FUL keo MV ve 0 va moi duong dan qua MV deu bien mat khoi
# bieu do. Nghi o dau thang moi la "khong chan gi".
_TRAN_O = {"FUL": (1,), "FDLM": (2, 3)}         # FDLM: toc do doi toi da moi vong quet
_SAN_O = {"FLL": (1,)}

_CHAN_VAO = re.compile(r"^CNT_IN\d*\((\d+)\)$")


def pin_use(code):
    """Than lenh goc DOC tung chan vao nhu the nao.

    -> {"so": {so chan doc lam so thuc}, "tran": {chan dat nguong tren},
        "san": {chan dat nguong duoi}} - rong het neu khong co than lenh.

    Mot chan co the vua la so vua la tran (HL-MV): "tran" la tap con cua "so"."""
    ra = {"so": set(), "tran": set(), "san": set()}
    for op, o in instrs_for(code) or []:
        for ten, bang in (("so", _SO_O), ("tran", _TRAN_O), ("san", _SAN_O)):
            for i in bang.get(op, ()):
                if i < len(o):
                    m = _CHAN_VAO.match(o[i].lstrip("-"))
                    if m:
                        ra[ten].add(int(m.group(1)))
    return ra


class DefSim:
    """Mo phong 1 khoi tram theo dung than lenh goc. Giao dien tuong thich AnalogSim:
    set_input(ten_chan, v) / set_param(ten_hoac_so, v) / step() -> {ten_chan_ra: gia tri}."""

    def __init__(self, code, dt=0.5):
        self.code = (code or "").upper()
        self.instrs = instrs_for(self.code) or []
        self.dt = float(dt)
        # khoa=True: chan khong ten / trung ten van noi day duoc (xem pin_wire_keys)
        self.pins = MD.pins_of(self.code, khoa=PIN_BY_NO)
        # So chan cua khoi - ranh gioi giua SO CHAN va SO THAM SO trong he TODEN.
        self._npin = max([int(n) for d in self.pins.values() for n in d] or [0])
        self._name2in = {nm: n for n, nm in self.pins.get("in", {}).items() if nm}
        self._name2out = {nm: n for n, nm in self.pins.get("out", {}).items() if nm}
        self.inputs = {}          # {ten_chan: gia tri}
        self.params = {}          # {ten_hoac_'P7': gia tri}
        self._prm = {}            # {paramno(int): gia tri}
        self.state = {}           # thanh ghi noi (Dw/Rw/Rf) - giu qua cac buoc
        self.ops = {}             # {OPS_IN2: 1} - nut Inc/Dec... tren tram van hanh
        self.out = {}             # {ten_chan_ra: gia tri}
        # TI cho bo tich phan noi. Logic GOC dat TI = chu ky quet (Rf001 = Ftime/1000)
        # nen moi vong quet cong THANG dau vao -> MV chay rat nhanh khi sai lech lon.
        # Dat ti_override = so giay de lam cham cho de quan sat: moi vong cong
        # dau_vao * dt / TI  (TI = so giay de di het mot luong bang dau vao).
        self.ti_override = None
        self._tmr = {}
        # Dong ho nao DANG DEM ma CHUA HET GIO. Chi cai nay moi noi duoc "cho them thi
        # con co gi de xem"; nhin _tmr thi khong biet, vi TON van dem tiep sau khi da
        # het gio. core/book_wave.py dung de biet giu them bao lau la du - 8205 can 360
        # vong quet (180 giay), 8206 chi can 6.
        self._cho_tmr = set()
        self._dt_buf = {}         # bo dem cho lenh tre van chuyen FDT
        # Dong ho trong than lenh (TON, FDT) chi duoc chay khi THOI GIAN THAT troi. Khi
        # nguoi dung chi doi 1 dau vao roi giai lai cho mach on dinh (settle chay hang
        # tram vong) ma van cho dong ho chay thi delay bi an sach - bao dong cai tre 30s
        # keu ngay lap tuc. sheet_dyn.run() bat co nay o duong "doi dau vao".
        self.freeze_tmr = False
        self._acc = None
        self._rung = False
        try:
            from .block_params import param_names
            self._pname2no = {v: k for k, v in param_names(self.code).items()}
        except Exception:
            self._pname2no = {}

    # ---------- cai dat ----------
    def set_input(self, name, val):
        self.inputs[name] = float(val)

    def set_param(self, name, val):
        """name co the la ten (MSR, ULD...) hoac so thu tu PARAMNO."""
        try:
            v = float(val)
        except (TypeError, ValueError):
            return
        self.params[name] = v
        no = None
        if isinstance(name, int) or (isinstance(name, str) and str(name).isdigit()):
            no = int(name)
        elif name in self._pname2no:
            no = self._pname2no[name]
        if no is not None:
            self._prm[no] = v

    def set_params_by_no(self, pm):
        """pm = {paramno(str/int): gia tri} lay thang tu CAD_BLOCK_PARAM (da gom ca
        gia tri nguoi dung ghi de trong 'Block parameters'). Dong thoi dien vao
        self.params theo TEN (MSR, ULD...) de hop cai dat hien duoc gia tri that."""
        no2name = {v: k for k, v in self._pname2no.items()}
        for k, v in (pm or {}).items():
            try:
                no = int(k)
                val = float(v)
            except (TypeError, ValueError):
                continue
            self._prm[no] = val
            nm = no2name.get(no)
            if nm:
                self.params[nm] = val

    def integ_keys(self):
        """Ten thanh ghi giu gia tri cua cac bo TICH PHAN trong than lenh (FITG)."""
        return [o[3].split("-")[0] for op, o in self.instrs if op == "FITG" and len(o) >= 4]

    def integ_out_pins(self):
        """Ten chan RA duoc cap tu bo tich phan (VD 820E: 'FMV1 Rf008,CNT_OUT2(15)'
        -> chan 15 = 'MV'). Dung de gieo gia tri xuat phat ra dung chan."""
        keys = set(self.integ_keys())
        pins = []
        for op, o in self.instrs:
            if op in ("FMV1", "MV1") and len(o) >= 2 and o[0] in keys:
                m = re.match(r"^CNT_OUT\d*\((\d+)\)$", o[1])
                if m:
                    nm = self.pins.get("out", {}).get(int(m.group(1)))
                    if nm and nm not in pins:
                        pins.append(nm)
        return pins

    def warm_start(self, value):
        """Nap DIEM XUAT PHAT cho bo tich phan (VD MV dang la 200) thay vi bat dau tu 0.
        LUU Y: day chi la TRO GIUP MO PHONG - khoi that KHONG co chan nao de dat MV ban
        dau; MV nam trong bo nho noi va duoc giu qua cac vong quet.
        Goi SAU khi da chay >=1 vong quet (xung 'vong quet dau' da tat) roi step() them
        1 lan de day gia tri ra chan. value = so, hoac {ten_chan_ra: so}."""
        keys = self.integ_keys()
        if not keys:
            return
        if isinstance(value, dict):
            vals = [float(v) for v in value.values() if v is not None]
        else:
            try:
                vals = [float(value)]
            except (TypeError, ValueError):
                return
        if not vals:
            return
        for i, k in enumerate(keys):
            self.state[k] = vals[i] if i < len(vals) else vals[0]
        # gieo luon ra DUNG chan ra cua bo tich phan de vong quet dau tien tren sheet
        # da thay gia tri xuat phat (khong phai 0)
        if isinstance(value, dict):
            for nm, v in value.items():
                if v is not None:
                    self.out[nm] = float(v)
        else:
            for i, nm in enumerate(self.integ_out_pins()):
                self.out[nm] = vals[i] if i < len(vals) else vals[0]

    def reset(self):
        self.state = {}
        self._tmr = {}
        self._cho_tmr = set()
        self.out = {}

    def input_meta(self):
        return {nm: {} for nm in self._name2in}

    # ---------- doc/ghi toan hang ----------
    def _chan(self, tok):
        """Toan hang TODEN -> ('in'|'out', ten_chan) hoac ('prm', so_tham_so). None = khong phai.

        Quy tac giai ma: chu cai = kieu du lieu, SO = so chan neu <= so chan cua khoi,
        nguoc lai la tham so thu (so - so chan).

        Do tren 236 ma TODEN co that trong 21 file .db cua du an, 2.808 toan hang:
        794 lan doc chan VAO, 267 lan ghi chan RA, 91 lan doc lai chan ra (hoi tiep noi
        bo), 254 lan tham so - va 0 lan ghi nham vao chan vao, 0 lan tro toi so chan
        khong ton tai. Doi chieu tiep voi tham so THAT trong CAD_BLOCK_PARAM:
          4013 DI_I  (2 chan): 'TONR D0001,X0004,...'      -> X0004 = PARAMNO 2 = 90 giay
          406C INL1_I(4 chan): 'ITG X0002,-D0001,X0006,..' -> X0006 = PARAMNO 2 = 600 giay
                               'UL ..,X0007' / 'LL ..,X0008' -> PARAMNO 3/4 = +100/-100
        Ca ba deu ra dung y nghia cua khoi."""
        m = _TOK_TODEN.match(tok)
        if not m:
            return None
        n = int(m.group(2))
        if n > self._npin:
            return ("prm", n - self._npin)
        for ben in ("in", "out"):
            nm = self.pins.get(ben, {}).get(n)
            if nm:
                return (ben, nm)
        return None

    def _get(self, tok):
        neg = tok.startswith("-")
        if neg:
            tok = tok[1:]
        v = self._get_raw(tok)
        return (0.0 if v > 0.5 else 1.0) if neg else v

    def _get_raw(self, tok):
        m = re.match(r"^CNT_IN\d*\((\d+)\)$", tok)
        if m:
            nm = self.pins.get("in", {}).get(int(m.group(1)))
            return float(self.inputs.get(nm, 0.0)) if nm else 0.0
        m = re.match(r"^CNT_OUT\d*\((\d+)\)$", tok)
        if m:
            nm = self.pins.get("out", {}).get(int(m.group(1)))
            return float(self.out.get(nm, 0.0)) if nm else 0.0
        m = re.match(r"^PRM_(\d+)$", tok)
        if m:
            return float(self._prm.get(int(m.group(1)) + 1, 0.0))   # PRM_n = PARAMNO n+1
        if tok == "Ftime":
            return self.dt * 1000.0
        if tok == "Bsec_fc":
            return 1.0
        if tok == "Bmin_c":
            # Than lenh goc dem theo VONG QUET: Bsec_fc = so vong/giay, Bmin_c = so
            # vong/phut. Engine nay dem theo GIAY THAT nen Bsec_fc = 1; giu dung ty le
            # thi Bmin_c = 60. Nho vay cong thuc doc nguoc cua hang
            # (da_troi = Rw_phut*60 + Rw_le/Bsec_fc) van ra dung so giay.
            return 60.0
        if tok == "Fsec_fc":
            # So vong quet/giay dang SO THUC. Cac tram SV, SV-BIAS, MV-POS, MV-FF-POS
            # doi han toc do (don vi/giay) ra buoc moi vong: 'F/ PRM_RL,Fsec_fc,Rf'
            # roi dua Rf vao FDLM/FUL. Tra 0 thi F/ chia 0 ra 0 -> SV dung yen mai.
            # Bsec_fc = 1 la de dem TON theo giay, con day phai la 1/dt that.
            return 1.0 / self.dt if self.dt > 0 else 1.0
        if tok.startswith("OPS_") or tok.startswith("OS_"):
            return float(self.ops.get(tok, 0.0))
        ch = self._chan(tok)
        if ch:
            if ch[0] == "prm":
                return float(self._prm.get(ch[1], 0.0))
            kho = self.inputs if ch[0] == "in" else self.out
            return float(kho.get(ch[1], 0.0))
        if tok in self.state:
            return float(self.state[tok])
        if _HEX.match(tok):
            # hang so hex kieu hang: '0001H' = bit 0, '0002H' = bit 1 (76 cho, lenh AR/XOR
            # cua ho AI/CA/CDA/DIA). float() khong doc duoc -> truoc day ra 0, thu bit hong.
            return float(int(tok[:-1], 16))
        try:
            return float(tok)
        except ValueError:
            return 0.0

    def _put(self, tok, v):
        m = re.match(r"^CNT_OUT\d*\((\d+)\)$", tok)
        if m:
            nm = self.pins.get("out", {}).get(int(m.group(1)))
            if nm:
                self.out[nm] = v
            return
        ch = self._chan(tok)
        if ch and ch[0] == "out":
            self.out[ch[1]] = v
            return
        if ch and ch[0] == "in":
            # Do duoc 0 truong hop tren 236 ma; giu lai de neu co thi khong am tham
            # de len chan vao that (se lam sai gia tri nguoi dung bom vao).
            self.state[tok] = v
            return
        self.state[tok] = v

    def _cho_ghi(self):
        """Dieu kien dang tich luy co cho phep lenh SO HOC ghi ket qua khong.

        Lenh so hoc chiu dieu kien y het FMV1, va chi AP CHO 1 LENH ngay sau chuoi A/OR
        (sau do dieu kien bi xoa). Doc ra tu chinh than lenh cua hang:
          - 8214 DUAL viet cap if/else vao CUNG mot o: 'A Dw003 / FUL Rf001,Rf002,Rf003'
            roi 'A -Dw003 / FLL Rf001,Rf002,Rf003' (bit 1 cua PRM_6 chon lay tri lon hon
            hay nho hon). Bo qua dieu kien thi lenh sau de len lenh truoc va ca 43 khoi
            DUAL cua du an luon lay MAX - sai voi cai dat.
          - 8226 SEQ-S viet thoi gian da troi bang 2 nhanh: 'A -Dw030 / F/ ...' (dong ho
            ngan) va 'A Dw030 / F+ ...' (dong ho dai).
        Va dieu kien KHONG duoc keo dai qua lenh thu hai: ngay sau cap if/else cua 8214 la
        'F+ Rf001,Rf002,Rf004' (tong de tinh trung binh) va 'FMV1 Rf003,Rf005' (dau ra mac
        dinh) - hai lenh do phai chay moi vong, khong phu thuoc Dw003."""
        return self._acc is None or self._acc > 0.5

    def _clear(self):
        self._acc = None
        self._rung = False

    # ---------- 1 vong quet ----------
    def _danh_dau_cho(self, key, dang_cho):
        """Ghi lai mot dong ho dang dem ma chua het gio. Goi moi vong quet cho moi dong
        ho, nen tap nay luon la hien trang chu khong phai dau vet cu."""
        if dang_cho:
            self._cho_tmr.add(key)
        else:
            self._cho_tmr.discard(key)

    def timer_pending(self):
        """Con dong ho nao dang dem ma chua het gio khong.

        -> True nghia la cho them vong quet nua thi con co cai de xem; False nghia la
        mach da dung yen, cho bao lau cung the (tru khi dau vao doi)."""
        return bool(self._cho_tmr)

    def step(self):
        ins = self.instrs
        self._clear()
        i = 0
        while i < len(ins):
            op, o = ins[i]

            if op in ("A", "OR"):
                vals = [self._get(x) for x in o]
                cur = (min(vals) if op == "A" else max(vals)) if len(vals) > 1 else (
                    vals[0] if vals else 0.0)
                cur = 1.0 if cur > 0.5 else 0.0
                if not self._rung:
                    self._acc = cur
                    self._rung = True
                elif op == "A":
                    self._acc = 1.0 if (self._acc > 0.5 and cur > 0.5) else 0.0
                else:
                    self._acc = 1.0 if (self._acc > 0.5 or cur > 0.5) else 0.0

            elif op == "OUT" and o:
                self._put(o[0], self._acc or 0.0)
                self._clear()          # OUT ket thuc dieu kien

            elif op == "FMV1" and len(o) >= 2:
                if self._acc is None or self._acc > 0.5:
                    self._put(o[1], self._get(o[0]))
                self._clear()

            elif op == "MV1" and len(o) >= 2:
                self._put(o[1], self._get(o[0])); self._clear()

            elif op == "F/" and len(o) >= 3:
                b = self._get(o[1])
                if self._cho_ghi():
                    self._put(o[2], self._get(o[0]) / b if b else 0.0)
                self._clear()
            elif op == "F*" and len(o) >= 3:
                if self._cho_ghi():
                    self._put(o[2], self._get(o[0]) * self._get(o[1]))
                self._clear()
            elif op == "F-" and len(o) >= 3:
                if self._cho_ghi():
                    self._put(o[2], self._get(o[0]) - self._get(o[1]))
                self._clear()
            elif op == "F+" and len(o) >= 3:
                if self._cho_ghi():
                    self._put(o[2], self._get(o[0]) + self._get(o[1]))
                self._clear()
            elif op == "FMED" and len(o) >= 4:
                # Hang goi la "Middle Value Selector" (MacroDef.db, macro 5116): lay tri
                # so NAM GIUA trong ba, khong phai trung binh cong. Khoi ba cam bien
                # sinh ra chinh la de mot cai hong khong keo duoc ket qua di - trung
                # binh cong thi no keo.
                if self._cho_ghi():
                    self._put(o[3], sorted(self._get(x) for x in o[:3])[1])
                self._clear()
            elif op == "FRCL" and o:
                # "Register Clear" (MacroDef.db, macro 5027/5028): xoa thanh ghi ve 0.
                if self._cho_ghi():
                    self._put(o[0], 0.0)
                self._clear()
            elif op == "FABS" and len(o) >= 2:
                if self._cho_ghi():
                    self._put(o[1], abs(self._get(o[0])))
                self._clear()
            elif op == "FNEG" and len(o) >= 2:
                if self._cho_ghi():
                    self._put(o[1], -self._get(o[0]))
                self._clear()

            elif op == "FUL" and len(o) >= 3:
                if self._cho_ghi():
                    self._put(o[2], min(self._get(o[0]), self._get(o[1])))
                self._clear()
            elif op == "FLL" and len(o) >= 3:
                if self._cho_ghi():
                    self._put(o[2], max(self._get(o[0]), self._get(o[1])))
                self._clear()

            elif op == "FITG" and len(o) >= 4:
                x = self._get(o[0]); en = self._get(o[1])
                ti = self.ti_override if self.ti_override else self._get(o[2])
                key = o[3].split("-")[0]
                cur = float(self.state.get(key, 0.0))
                if en > 0.5:
                    cur += x * (self.dt / ti) if ti else x
                self._put(key, cur); self._clear()

            elif op == "TON" and len(o) >= 3:
                T = self._get(o[0]); key = o[2]
                on = bool(self._acc and self._acc > 0.5)
                buoc = 0.0 if self.freeze_tmr else self.dt
                self._tmr[key] = (self._tmr.get(key, 0.0) + buoc) if on else 0.0
                # Ghi so giay DA DEM vao thanh ghi lam viec (toan hang 2): than lenh goc
                # doc nguoc cho nguoi van hanh xem (vd 8226 SEQ-S: 'CBF Rw031,Rf013' roi
                # 'F/ Rf013,Bsec_fc,Rf003' = da troi bao lau, 'F- PRM_3,Rf003,Rf005' =
                # con lai bao lau). Khong ghi thi hai o do luon hien 0 - khong sai mach
                # nhung mat het y nghia.
                self._put(o[1], self._tmr[key])
                xong = on and self._tmr[key] >= T
                self._danh_dau_cho(key, on and not xong)
                self._put(key, 1.0 if xong else 0.0)
                self._clear()

            elif op == "XOR" and len(o) >= 3:
                # XOR THEO WORD giong AR: work = a ^ b; acc = 1 neu KHAC 0 (tuc a != b).
                # Ca 148 cho dung trong TAG_MCR.DEF deu la 'XOR a,b,Rw / OUT Dw' de SO
                # KHAC: 'XOR OS_CAT,PRM_n' = nhom bao dong khong khop -> phai tu xac nhan,
                # 'XOR PRM_3,0' = tham so khac 0, 'XOR PRM_2,1' = che do khac 1.
                # Ban cu xoa acc nen OUT luon ghi 0: bao dong coi nhu da xac nhan san va
                # nhanh 'A x,-Dw' luon chay.
                r = int(self._get(o[0])) ^ int(self._get(o[1]))
                self._put(o[2], float(r))
                self._acc = 1.0 if r else 0.0
                self._rung = False

            elif op == "TONL" and len(o) >= 5:
                # TON dai ngay: TONL Bmin_c, T_phut, w_le, w_phut, q
                # Giong TON nhung nguong dat tinh bang PHUT, va so da dem duoc CHIA DOI
                # ra hai thanh ghi (so phut tron + phan giay le) de khong tran o 16 bit.
                # Cua hang tach nhu vay vi TON dem theo vong quet, tran o ~30000 vong -
                # chinh la cho khoi 8226 SEQ-S chuyen sang TONL khi thoi gian dat qua dai.
                mot_phut = self._get(o[0]) or 60.0
                T = self._get(o[1]) * mot_phut
                key = o[4]
                on = bool(self._acc and self._acc > 0.5)
                buoc = 0.0 if self.freeze_tmr else self.dt
                self._tmr[key] = (self._tmr.get(key, 0.0) + buoc) if on else 0.0
                da = self._tmr[key]
                phut = float(int(da // mot_phut))
                self._put(o[2], da - phut * mot_phut)     # phan giay le trong phut nay
                self._put(o[3], phut)                     # so phut tron
                self._danh_dau_cho(key, on and da < T)
                self._put(key, 1.0 if (on and da >= T) else 0.0)
                self._clear()

            elif op in ("CFB", "CBF") and len(o) >= 2:
                # CFB doi so thuc -> o so nguyen, CBF doi nguoc lai. Engine giu moi o la
                # float nen ca hai chieu deu chi la chep gia tri.
                if self._cho_ghi():
                    self._put(o[1], self._get(o[0]))
                self._clear()

            elif op == "LH" and o:
                # Chot tu giu (latch hold): o = ket qua dieu kien dang tich luy. Than lenh
                # goc luon viet kem vong hoi tiep, vd 8216 SEL-2PB:
                #   OR Dw003,Dw001 / A -Dw002 / LH Dw003  =  Dw003 = (Dw003|dat) & !xoa
                # nen chi can ghi thang acc, chinh vong hoi tiep lo phan GIU.
                self._put(o[0], self._acc or 0.0); self._clear()

            elif op == "AR" and len(o) >= 3:
                # thu bit: work = a AND b (theo bit); acc = 1 neu khac 0
                # VD 'AR PRM_2,0001H,Rw001 / OUT Dw014' = thu bit 0 cua tham so 2
                a = int(self._get(o[0])); b = int(self._get(o[1]))
                r = a & b
                self._put(o[2], float(r))
                self._acc = 1.0 if r else 0.0
                self._rung = False

            elif op == "SET" and o:
                if self._acc is None or self._acc > 0.5:      # dat bit khi dieu kien dung
                    self._put(o[0], 1.0)
                self._clear()
            elif op == "CL" and o:
                if self._acc is None or self._acc > 0.5:      # xoa bit khi dieu kien dung
                    self._put(o[0], 0.0)
                self._clear()

            elif op in ("FCP+", "FCP-") and len(o) >= 4:
                # so sanh CO TRE (hysteresis): FCP+ x,nguong_bat,nguong_tat,bit
                #   bat khi x >= nguong_bat, tat khi x < nguong_tat, giua thi GIU nguyen
                # FCP- nguoc lai (canh bao thap)
                x = self._get(o[0]); on = self._get(o[1]); off = self._get(o[2])
                cur = float(self.state.get(o[3], 0.0))
                if op == "FCP+":
                    q = 1.0 if x >= on else (0.0 if x < off else cur)
                else:
                    q = 1.0 if x <= on else (0.0 if x > off else cur)
                self._put(o[3], q); self._clear()

            elif op == "FDLM" and len(o) >= 5:
                # han toc do doi (rate limiter): out bam theo in, moi vong quet doi toi da
                # +up / -dn (VD RLMV cua tram MV-POS)
                tgt = self._get(o[0]); en = self._get(o[1])
                up = abs(self._get(o[2])); dn = abs(self._get(o[3]))
                # Vong quet DAU TIEN thi lay thang tgt lam diem xuat phat: o nho nay la
                # mot dia chi THUC trong than lenh, luc bat dau mo phong thi tram that dang
                # o trang thai xac lap chu khong khoi dong tu 0 - xuat phat tu 0 se de ra
                # mot cu bo gia tao, dai bang dung quang duong ramp. Cung ly do voi hang
                # doi cua FDT ben duoi (duoc nap day bang gia tri dang co, khong nap 0).
                cur = float(self.state.get(o[4], tgt))
                # Khong bo them khi dong ho THAT chua troi: mot lan ve lai sheet chay toi
                # 300 vong quet, du de an gon ca quang ramp va nguoi dung chi thay out bang
                # y in. Dung mot loi voi nhom khoi ve thang tren ban ve - xem freeze_rate
                # trong core/sheet_dyn.py.
                if en > 0.5 and not self.freeze_tmr:
                    cur = min(tgt, cur + up) if tgt > cur else max(tgt, cur - dn)
                self._put(o[4], cur); self._clear()

            elif op == "FDT" and len(o) >= 5:
                # tre van chuyen (dead time): out = in cua T giay truoc
                x = self._get(o[0]); en = self._get(o[1]); T = self._get(o[2])
                key = o[4].split("-")[0]
                buf = self._dt_buf.setdefault(key, [])
                if not self.freeze_tmr:      # dong bang: khong day them, khong cat bot.
                    if en > 0.5:             # (dat dt=0 thi n tut ve 1 va XOA sach hang doi)
                        buf.append(x)
                    n = max(1, int(round(T / self.dt))) if self.dt else 1
                    while len(buf) > n:
                        buf.pop(0)
                self._put(key, buf[0] if buf else x); self._clear()

            else:
                self._clear()          # lenh chua ho tro: bo qua, khong lam dut mach
            i += 1
        return dict(self.out)


# ---------------------------------------------------------------- nut AUT cua tram
_AUT_RA = "Auto"        # ten chan ra "che do Tu dong" hang in tren ban ve
_AUT_QUET = 3           # so vong quet du de chot Tu dong bat len
_AUT = {}               # (ma, the he cache) -> ten nut / None


def auto_ops(code):
    """Nut AUT tren mat tram: bam mot cai la khoi vao che do Tu dong.

    -> ten nut ('OPS_IN3'...) hoac None neu khoi khong co che do Tu dong.

    KHONG chep tay theo ma khoi: do tren 10 ma tram thi so nut KHAC NHAU - OPS_IN3 o
    MV-POS/SV-MV/PID-MV/PID-SV-MV, OPS_IN5 o MV/MV-FF/MV-FF-POS/SV/SV-MV(8304), va
    SV-BIAS (8211) khong co nut nao. Chep cung mot so cho ca ho thi sai IM LANG: nguoi
    dung tick "nut AUT" ma tram khong doi che do, khong ai bao gi.

    Cach lam: bam thu tung nut co mat trong than lenh goc, nut nao lam chan ra 'Auto'
    len 1 thi do la nut AUT. Dung chinh may chay logic nen khoi nao sau nay doi than
    lenh la ket qua doi theo."""
    code = (code or "").upper()
    khoa = (code, _CACHE_GEN)
    if khoa not in _AUT:
        _AUT.clear()                    # doi loai CPU -> than lenh khac -> do lai
        _AUT[khoa] = _do_nut_aut(code)
    return _AUT[khoa]


def _do_nut_aut(code):
    ins = instrs_for(code)
    if not ins:
        return None
    sim = DefSim(code)
    so_ra = [n for n, ten in MD.pins_of(code).get("out", {}).items() if ten == _AUT_RA]
    if not so_ra:
        return None                     # khoi khong co chan ra Tu dong (vd 8211 SV-BIAS)
    ten_ra = sim.pins.get("out", {}).get(so_ra[0])
    nut = sorted({t for _op, o in ins for x in o for t in _NUT_TRAM.findall(x)},
                 key=lambda s: int(s[6:]))
    return next((n for n in nut if _bam_thu(code, n, ten_ra)), None)


_NUT_TRAM = re.compile(r"OPS_IN\d+")


def _bam_thu(code, nut, ten_ra):
    """Bam nut do dung 1 vong quet roi nha: chan ra Tu dong co len 1 va O LAI khong."""
    sim = DefSim(code)
    ra = 0.0
    for i in range(_AUT_QUET):
        sim.ops[nut] = 1.0 if i == 0 else 0.0
        ra = sim.step().get(ten_ra, 0.0)
    return ra > 0.5


def vao_tu_dong(sim):
    """Bam nut AUT dung mot cai luc khoi 'len dien', roi NHA ra.

    Bam roi nha chu khong giu: giu mai thi nut MAN het tac dung - do duoc tren ca 9 ma
    tram, chot Tu dong bi dat lai dung mot vong quet roi tu bat lai ngay vong sau. Nha
    ra thi chot con nguyen (than lenh tu giu) ma nguoi van hanh van ve tay duoc, dung
    nhu mot cai nut that tren mat tram.

    -> True neu da bam duoc (khoi co che do Tu dong)."""
    nut = auto_ops(getattr(sim, "code", "")) if hasattr(sim, "ops") else None
    if not nut:
        return False
    dong = sim.freeze_tmr                # vong quet 'len dien' khong duoc an mat delay
    sim.freeze_tmr = True
    sim.ops[nut] = 1.0
    try:
        sim.step()
    finally:
        sim.ops[nut] = 0.0
        sim.freeze_tmr = dong
    return True
