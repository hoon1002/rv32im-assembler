#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rv32asm.py — 최소 기능 RV32IM(+Zicsr) 어셈블러

  입력 : prog.s  (단일 파일, 링커 없음)
  출력 : prog.bin (text ‖ 0패딩 ‖ data raw 이미지, 0x00010000 에 로드)
         prog.lst (주소 · 기계어 · 확장된 명령 · 원본 소스 + 심볼 테이블)
         prog.elf (선택, --elf: CPUlator 의 File → Load ELF Executable 용 포장)

사용법:
  python3 rv32asm.py prog.s                 # prog.bin, prog.lst 생성
  python3 rv32asm.py prog.s -o out.bin      # 출력 이름 지정
  python3 rv32asm.py prog.s --elf           # prog.elf 도 생성
  python3 rv32asm.py prog.s --no-lst        # 리스팅 생략

구조 (Two-pass):
  Pass 1  줄을 읽어 영역(.text/.data/.bss)별 위치 카운터로 라벨 주소를 정한다.
          명령 4바이트, li 는 4 또는 8바이트, la 는 항상 8바이트.
  배치    text 0x10000, data = text 끝을 16바이트로 올림, bss = data 끝을 16바이트로 올림.
  Pass 2  모든 명령을 32비트로 인코딩하고 데이터 지시어 값을 채운다.
  출력    오류가 하나라도 있으면 .bin 을 만들지 않는다.
"""

import argparse
import os
import struct
import sys

# ─────────────────────────────────────────────────────────────────────────────
# 1. 상수 · 테이블
# ─────────────────────────────────────────────────────────────────────────────

TEXT_START = 0x00010000
STACK_TOP = 0x00040000
SECTION_ALIGN = 16

SECTIONS = ("text", "data", "bss")
SEC_LETTER = {"text": "T", "data": "D", "bss": "B"}

# 정수 레지스터: x0~x31 + ABI 이름
ABI_NAMES = ["zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
             "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
             "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
             "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6"]
REGS = {f"x{i}": i for i in range(32)}
REGS.update({name: i for i, name in enumerate(ABI_NAMES)})
REGS["fp"] = 8

# 이름으로 쓸 수 있는 CSR (그 외는 숫자로 받는다)
CSRS = {
    "mstatus": 0x300, "mie": 0x304, "mtvec": 0x305, "mscratch": 0x340,
    "mepc": 0x341, "mcause": 0x342, "mtval": 0x343, "mip": 0x344,
    "mhartid": 0xF14,
}
CSR_NAME_OF = {v: k for k, v in CSRS.items()}

# opcode
OP_R, OP_IMM, OP_LOAD, OP_STORE = 0b0110011, 0b0010011, 0b0000011, 0b0100011
OP_BRANCH, OP_JALR, OP_JAL = 0b1100011, 0b1100111, 0b1101111
OP_LUI, OP_AUIPC, OP_SYSTEM, OP_FENCE = 0b0110111, 0b0010111, 0b1110011, 0b0001111

# R-type: 이름 → (funct7, funct3)      정수 10 + M 확장 8 = 18개
R_TYPE = {
    "add": (0x00, 0b000), "sub": (0x20, 0b000), "sll": (0x00, 0b001),
    "slt": (0x00, 0b010), "sltu": (0x00, 0b011), "xor": (0x00, 0b100),
    "srl": (0x00, 0b101), "sra": (0x20, 0b101), "or": (0x00, 0b110),
    "and": (0x00, 0b111),
    "mul": (0x01, 0b000), "mulh": (0x01, 0b001), "mulhsu": (0x01, 0b010),
    "mulhu": (0x01, 0b011), "div": (0x01, 0b100), "divu": (0x01, 0b101),
    "rem": (0x01, 0b110), "remu": (0x01, 0b111),
}
# I-type 즉시값 연산 (shift 제외)
I_ALU = {"addi": 0b000, "slti": 0b010, "sltiu": 0b011,
         "xori": 0b100, "ori": 0b110, "andi": 0b111}
# shift 즉시값: 이름 → (imm[11:5], funct3)
I_SHIFT = {"slli": (0x00, 0b001), "srli": (0x00, 0b101), "srai": (0x20, 0b101)}
# 로드
LOADS = {"lb": 0b000, "lh": 0b001, "lw": 0b010, "lbu": 0b100, "lhu": 0b101}
# 스토어
STORES = {"sb": 0b000, "sh": 0b001, "sw": 0b010}
# 분기
BRANCHES = {"beq": 0b000, "bne": 0b001, "blt": 0b100,
            "bge": 0b101, "bltu": 0b110, "bgeu": 0b111}
# CSR 명령: 이름 → funct3
CSR_REG = {"csrrw": 0b001, "csrrs": 0b010, "csrrc": 0b011}
CSR_IMM = {"csrrwi": 0b101, "csrrsi": 0b110, "csrrci": 0b111}
# 인자 없는 고정 인코딩
FIXED = {"ecall": 0x00000073, "ebreak": 0x00100073, "fence": 0x0FF0000F,
         "mret": 0x30200073, "wfi": 0x10500073}

# R-type 이름 + 즉시값 3번째 피연산자 → I-type 으로 바꿔 주는 별칭 (GNU as 와 동일)
R_TO_I = {"add": "addi", "slt": "slti", "sltu": "sltiu", "xor": "xori",
          "or": "ori", "and": "andi", "sll": "slli", "srl": "srli", "sra": "srai"}

DIRECTIVES = {".text", ".data", ".bss", ".globl", ".global", ".equ",
              ".byte", ".half", ".word", ".ascii", ".asciz", ".space", ".align"}


# ─────────────────────────────────────────────────────────────────────────────
# 2. 오류
# ─────────────────────────────────────────────────────────────────────────────

class AsmError(Exception):
    """한 줄에서 발생한 어셈블 오류. 줄 번호는 호출 쪽에서 붙인다."""


class NotConstant(Exception):
    """Pass 1 에서 값이 아직 정해지지 않은 심볼(라벨 주소 등)을 만났을 때."""


# ─────────────────────────────────────────────────────────────────────────────
# 3. 문자 상수 · 문자열 · 줄 분해
# ─────────────────────────────────────────────────────────────────────────────

SIMPLE_ESC = {"n": 10, "t": 9, "r": 13, "0": 0, "\\": 92, '"': 34, "'": 39,
              "b": 8, "f": 12, "v": 11, "a": 7, "e": 27}


def read_escape(s, i):
    """s[i] 는 백슬래시 다음 글자. (바이트값, 다음 인덱스) 를 돌려준다."""
    if i >= len(s):
        raise AsmError("백슬래시 뒤에 글자가 없음")
    c = s[i]
    if c == "x":                                    # \xHH
        j = i + 1
        while j < len(s) and j < i + 3 and s[j] in "0123456789abcdefABCDEF":
            j += 1
        if j == i + 1:
            raise AsmError("\\x 뒤에 16진 숫자가 없음")
        return int(s[i + 1:j], 16), j
    if c in "01234567":                             # \0, \NNN (8진)
        j = i
        while j < len(s) and j < i + 3 and s[j] in "01234567":
            j += 1
        return int(s[i:j], 8) & 0xFF, j
    if c in SIMPLE_ESC:
        return SIMPLE_ESC[c], i + 1
    raise AsmError(f"알 수 없는 이스케이프 '\\{c}'")


def parse_string(tok):
    """'"..."' 토큰 → bytes. 이스케이프 처리, 비ASCII 는 UTF-8."""
    tok = tok.strip()
    if len(tok) < 2 or tok[0] != '"' or tok[-1] != '"':
        raise AsmError(f"문자열이 아님: {tok}")
    body, out, i = tok[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            v, i = read_escape(body, i + 1)
            out.append(v)
        elif ch == '"':
            raise AsmError("문자열 안의 따옴표는 \\\" 로 써야 함")
        else:
            out += ch.encode("utf-8")
            i += 1
    return bytes(out)


def strip_comment(line):
    """# 부터 줄 끝까지 지운다. 문자열 / 문자 상수 안의 # 는 그대로 둔다."""
    quote, i = None, 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return line[:i]
        i += 1
    return line


def split_operands(s):
    """쉼표로 피연산자를 나눈다. 따옴표 · 괄호 안의 쉼표는 무시한다."""
    parts, cur, depth, quote, i = [], [], 0, None, 0
    while i < len(s):
        ch = s[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(s):
                cur.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur.append(ch)
        elif ch == "(":
            depth += 1
            cur.append(ch)
        elif ch == ")":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    last = "".join(cur).strip()
    if parts or last:
        parts.append(last)
    if any(p == "" for p in parts):
        raise AsmError("빈 피연산자 (쉼표가 연속되거나 끝에 있음)")
    return parts


def is_ident_start(c):
    return c.isalpha() or c in "_."


def is_ident_char(c):
    return c.isalnum() or c in "_.$"


def split_labels(text):
    """줄 앞의 'name:' 들을 떼어 낸다 (여러 개 가능). → (labels, 나머지)"""
    labels = []
    while True:
        s = text.lstrip()
        if not s or not is_ident_start(s[0]):
            return labels, s
        j = 1
        while j < len(s) and is_ident_char(s[j]):
            j += 1
        k = j
        while k < len(s) and s[k] in " \t":
            k += 1
        if k < len(s) and s[k] == ":":
            labels.append(s[:j])
            text = s[k + 1:]
        else:
            return labels, s


# ─────────────────────────────────────────────────────────────────────────────
# 4. 수식 평가기 (C 와 같은 우선순위)
#    단항  - + ~ !     >  * / %  >  + -  >  << >>  >  &  >  ^  >  |
# ─────────────────────────────────────────────────────────────────────────────

def tokenize_expr(s):
    toks, i = [], 0
    while i < len(s):
        c = s[i]
        if c in " \t":
            i += 1
        elif c.isdigit():
            j = i
            while j < len(s) and (s[j].isalnum() or s[j] == "_"):
                j += 1
            toks.append(("num", parse_number(s[i:j])))
            i = j
        elif c == "'":
            # 문자 상수 'A' / '\n'
            if i + 1 >= len(s):
                raise AsmError("문자 상수가 끝나지 않음")
            if s[i + 1] == "\\":
                v, j = read_escape(s, i + 2)
            else:
                v, j = ord(s[i + 1]), i + 2
            if j >= len(s) or s[j] != "'":
                raise AsmError("문자 상수가 끝나지 않음 (닫는 ' 필요)")
            toks.append(("num", v))
            i = j + 1
        elif is_ident_start(c):
            j = i + 1
            while j < len(s) and is_ident_char(s[j]):
                j += 1
            toks.append(("id", s[i:j]))
            i = j
        elif s.startswith("<<", i) or s.startswith(">>", i):
            toks.append(("op", s[i:i + 2]))
            i += 2
        elif c in "+-*/%&|^~!()":
            toks.append(("op", c))
            i += 1
        else:
            raise AsmError(f"수식에 쓸 수 없는 글자 '{c}'")
    return toks


def parse_number(t):
    tl = t.lower().replace("_", "")
    try:
        if tl.startswith("0x"):
            return int(tl[2:], 16)
        if tl.startswith("0b"):
            return int(tl[2:], 2)
        if tl.startswith("0o"):
            return int(tl[2:], 8)
        if len(tl) > 1 and tl[0] == "0":            # GNU as 와 같이 0 으로 시작하면 8진
            return int(tl, 8)
        return int(tl, 10)
    except ValueError:
        raise AsmError(f"잘못된 숫자 '{t}'") from None


BIN_PREC = {"|": 1, "^": 2, "&": 3, "<<": 4, ">>": 4,
            "+": 5, "-": 5, "*": 6, "/": 6, "%": 6}


class Expr:
    """수식 하나를 파싱해 정수로 계산한다. resolve(name) 으로 심볼 값을 얻는다.
    uses_label 은 수식이 주소(라벨 · '.')를 썼는지 표시한다 → 분기 대상 해석에 사용."""

    def __init__(self, text, resolve):
        self.text = text.strip()
        if not self.text:
            raise AsmError("값이 비어 있음")
        self.resolve = resolve
        self.toks = tokenize_expr(self.text)
        self.pos = 0
        self.uses_label = False

    def value(self):
        v = self.parse(0)
        if self.pos != len(self.toks):
            raise AsmError(f"수식을 끝까지 해석하지 못함: '{self.text}'")
        return v

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self, min_prec):
        left = self.unary()
        while True:
            kind, op = self.peek()
            if kind != "op" or op not in BIN_PREC or BIN_PREC[op] < min_prec:
                return left
            self.take()
            right = self.parse(BIN_PREC[op] + 1)
            left = self.apply(op, left, right)

    def apply(self, op, a, b):
        if op == "+": return a + b
        if op == "-": return a - b
        if op == "*": return a * b
        if op in "/%":
            if b == 0:
                raise AsmError("0 으로 나눔")
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q                              # C 처럼 0 방향 절사
            return q if op == "/" else a - q * b
        if op == "<<": return a << (b & 63)
        if op == ">>": return a >> (b & 63)
        if op == "&": return a & b
        if op == "|": return a | b
        if op == "^": return a ^ b
        raise AsmError(f"연산자 오류 {op}")

    def unary(self):
        kind, v = self.take()
        if kind == "op" and v in "-+~!":
            x = self.unary()
            return {"-": -x, "+": x, "~": ~x, "!": int(x == 0)}[v]
        if kind == "op" and v == "(":
            x = self.parse(0)
            k2, v2 = self.take()
            if (k2, v2) != ("op", ")"):
                raise AsmError(f"괄호가 닫히지 않음: '{self.text}'")
            return x
        if kind == "num":
            return v
        if kind == "id":
            val, is_label = self.resolve(v)
            if is_label:
                self.uses_label = True
            return val
        raise AsmError(f"수식 문법 오류: '{self.text}'")


# ─────────────────────────────────────────────────────────────────────────────
# 5. 인코딩 함수 (포맷 6종)
# ─────────────────────────────────────────────────────────────────────────────

def check_range(v, lo, hi, what):
    if not lo <= v <= hi:
        raise AsmError(f"{what} 범위 초과: {v} (허용 {lo} ~ {hi})")


def enc_r(f7, rs2, rs1, f3, rd, op):
    return (f7 << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def enc_i(imm, rs1, f3, rd, op):
    check_range(imm, -2048, 2047, "12비트 즉시값")
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (f3 << 12) | (rd << 7) | op


def enc_s(imm, rs2, rs1, f3, op):
    check_range(imm, -2048, 2047, "12비트 오프셋")
    imm &= 0xFFF
    return ((imm >> 5) << 25) | (rs2 << 20) | (rs1 << 15) | (f3 << 12) \
        | ((imm & 0x1F) << 7) | op


def enc_b(off, rs2, rs1, f3, op):
    if off & 1:
        raise AsmError(f"분기 오프셋이 홀수: {off}")
    check_range(off, -4096, 4094, "분기 거리(±4 KiB)")
    o = off & 0x1FFF
    return (((o >> 12) & 1) << 31) | (((o >> 5) & 0x3F) << 25) | (rs2 << 20) \
        | (rs1 << 15) | (f3 << 12) | (((o >> 1) & 0xF) << 8) \
        | (((o >> 11) & 1) << 7) | op


def enc_u(imm20, rd, op):
    check_range(imm20, 0, 0xFFFFF, "20비트 상위 즉시값")
    return (imm20 << 12) | (rd << 7) | op


def enc_j(off, rd, op):
    if off & 1:
        raise AsmError(f"점프 오프셋이 홀수: {off}")
    check_range(off, -(1 << 20), (1 << 20) - 2, "jal 거리(±1 MiB)")
    o = off & 0x1FFFFF
    return (((o >> 20) & 1) << 31) | (((o >> 1) & 0x3FF) << 21) \
        | (((o >> 11) & 1) << 20) | (((o >> 12) & 0xFF) << 12) | (rd << 7) | op


def sext(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def to_signed32(v, what="32비트 값"):
    check_range(v, -(1 << 31), (1 << 32) - 1, what)
    return sext(v, 32)


def hi_lo(v):
    """32비트 값을 lui/auipc 의 hi(20비트) 와 addi 의 lo(12비트, 부호) 로 나눈다.
    lo 가 음수가 되면(하위 12비트 ≥ 0x800) hi 에 1을 더해 보정한다."""
    v = sext(v, 32)
    hi = ((v + 0x800) >> 12) & 0xFFFFF
    lo = sext(v, 12)
    return hi, lo


# ─────────────────────────────────────────────────────────────────────────────
# 6. 어셈블러
# ─────────────────────────────────────────────────────────────────────────────

class Item:
    """Pass 1 이 만든 한 덩어리 (명령 하나 또는 데이터 지시어 하나)."""
    __slots__ = ("kind", "sec", "off", "size", "lineno", "src", "mn", "ops",
                 "data", "words")

    def __init__(self, kind, sec, off, size, lineno, src, mn=None, ops=None):
        self.kind, self.sec, self.off, self.size = kind, sec, off, size
        self.lineno, self.src, self.mn, self.ops = lineno, src, mn, ops
        self.data = b""        # Pass 2 결과 바이트
        self.words = []        # 명령이면 [(word, 확장된 명령 문자열)]


class Assembler:
    def __init__(self, source, filename="prog.s"):
        self.filename = filename
        self.lines = source.splitlines()
        self.errors = []       # (lineno, msg)
        self.warnings = []
        self.labels = {}       # name → (sec, off, lineno)
        self.equs = {}         # name → (expr_text, lineno)
        self.equ_cache = {}
        self.globls = set()
        self.items = []
        self.base = {"text": TEXT_START, "data": 0, "bss": 0}
        self.size = {s: 0 for s in SECTIONS}
        self.bss_end = 0
        self._evaluating = set()
        self.cur_pc = 0

    # ── 오류 기록 ────────────────────────────────────────────────────────────
    def error(self, lineno, msg):
        self.errors.append((lineno, msg))

    def warn(self, lineno, msg):
        self.warnings.append((lineno, msg))

    def fmt(self, lineno, kind, msg):
        src = self.lines[lineno - 1].strip() if 0 < lineno <= len(self.lines) else ""
        return f"{self.filename}:{lineno}: {kind}: {msg}\n    {src}"

    # ── 심볼 해석 ────────────────────────────────────────────────────────────
    def predefined(self, name, final):
        """미리 정의된 심볼 5개. (값, 주소인가) 또는 None."""
        if name == "TEXT_START":
            return TEXT_START, False
        if name == "_stack_top":
            return STACK_TOP, False
        if name in ("_data_start", "_bss_start", "_bss_end"):
            if not final:
                raise NotConstant(name)
            return {"_data_start": self.base["data"], "_bss_start": self.base["bss"],
                    "_bss_end": self.bss_end}[name], True
        return None

    def make_resolver(self, final):
        """final=False : Pass 1 용. 라벨 주소처럼 아직 모르는 값은 NotConstant.
           final=True  : Pass 2 용. 모르는 이름은 '미정의 심볼' 오류."""
        def resolve(name):
            if name == ".":
                if not final:
                    raise NotConstant(".")
                return self.cur_pc, True
            p = self.predefined(name, final)
            if p is not None:
                return p
            if name in self.equs:
                return self.eval_equ(name, final)
            if name in self.labels:
                if not final:
                    raise NotConstant(name)
                sec, off, _ = self.labels[name]
                return self.base[sec] + off, True
            if name in REGS:
                raise AsmError(f"레지스터 '{name}' 를 값 자리에 쓸 수 없음")
            if not final:
                raise NotConstant(name)       # 뒤에 정의될 수도 있음
            raise AsmError(f"미정의 심볼 '{name}'")
        return resolve

    def eval_equ(self, name, final):
        key = (name, final)
        if key in self.equ_cache:
            return self.equ_cache[key]
        if name in self._evaluating:
            raise AsmError(f".equ '{name}' 가 자기 자신을 참조함")
        self._evaluating.add(name)
        try:
            e = Expr(self.equs[name][0], self.make_resolver(final))
            v = e.value()
            res = (v, e.uses_label)
        finally:
            self._evaluating.discard(name)
        self.equ_cache[key] = res
        return res

    def eval(self, text, final=True):
        e = Expr(text, self.make_resolver(final))
        return e.value(), e.uses_label

    def value(self, text):
        return self.eval(text, True)[0]

    def const_value(self, text):
        """Pass 1 에서 크기를 정할 때 쓰는 값. 정할 수 없으면 NotConstant."""
        return self.eval(text, False)[0]

    # ── Pass 1 ───────────────────────────────────────────────────────────────
    def parse_line(self, raw):
        """한 줄 → (labels, mnemonic, operands)"""
        text = strip_comment(raw).strip()
        labels, rest = split_labels(text)
        if not rest:
            return labels, None, []
        parts = rest.split(None, 1)
        mn = parts[0].lower()
        if mn[:1].isdigit() and mn.rstrip(":").isdigit():
            raise AsmError(f"지역 라벨 '{mn}' 은 지원하지 않음 (이름 있는 라벨을 쓰세요)")
        ops = split_operands(parts[1]) if len(parts) > 1 else []
        return labels, mn, ops

    def insn_size(self, mn, ops):
        if mn == "li":
            if len(ops) != 2:
                raise AsmError("li 는 피연산자 2개 (li rd, imm)")
            try:
                v = to_signed32(self.const_value(ops[1]), "li 즉시값")
            except NotConstant:
                return 8                       # 라벨 등 → 항상 lui + addi
            return 4 if -2048 <= v <= 2047 else 8
        if mn in ("la", "lla"):
            return 8
        return 4

    def pass1(self):
        self.items, self.labels, self.equs = [], {}, {}
        self.equ_cache, self.globls = {}, set()
        self.errors, self.warnings = [], []
        loc = {s: 0 for s in SECTIONS}
        sec = "text"                           # 지시어가 없으면 .text 로 시작

        for lineno, raw in enumerate(self.lines, 1):
            try:
                labels, mn, ops = self.parse_line(raw)
            except AsmError as e:
                self.error(lineno, str(e))
                continue

            for lab in labels:
                if lab in self.labels or lab in self.equs or \
                        self.predefined_name(lab) or lab in REGS:
                    self.error(lineno, f"중복 정의된 라벨 '{lab}'")
                else:
                    self.labels[lab] = (sec, loc[sec], lineno)
            if mn is None:
                continue

            try:
                if mn.startswith("."):
                    sec = self.directive_pass1(mn, ops, sec, loc, lineno, raw)
                else:
                    if sec == "bss":
                        raise AsmError(".bss 에는 명령을 쓸 수 없음")
                    if loc[sec] % 4:
                        raise AsmError("명령 주소가 4의 배수가 아님 (앞에 .align 2 필요)")
                    if mn not in KNOWN_MNEMONICS:
                        raise AsmError(f"알 수 없는 명령 '{mn}'")
                    size = self.insn_size(mn, ops)
                    self.items.append(Item("insn", sec, loc[sec], size, lineno, raw, mn, ops))
                    loc[sec] += size
            except AsmError as e:
                self.error(lineno, str(e))

        return loc

    @staticmethod
    def predefined_name(n):
        return n in ("TEXT_START", "_data_start", "_bss_start", "_bss_end", "_stack_top")

    def directive_pass1(self, mn, ops, sec, loc, lineno, raw):
        if mn not in DIRECTIVES:
            raise AsmError(f"지원하지 않는 지시어 '{mn}'")

        if mn in (".text", ".data", ".bss"):
            if ops:
                raise AsmError(f"{mn} 는 피연산자가 없음")
            return mn[1:]

        if mn in (".globl", ".global"):
            if not ops:
                raise AsmError(f"{mn} 뒤에 심볼 이름이 필요함")
            for o in ops:
                self.globls.add(o.strip())
            return sec

        if mn == ".equ":
            if len(ops) != 2:
                raise AsmError(".equ 는 '.equ NAME, value' 형식")
            name = ops[0].strip()
            if not name or not is_ident_start(name[0]) or \
                    not all(is_ident_char(c) for c in name):
                raise AsmError(f".equ 이름이 잘못됨 '{name}'")
            if name in self.equs or name in self.labels or \
                    self.predefined_name(name) or name in REGS:
                raise AsmError(f"'{name}' 는 이미 정의됨 (.equ 재정의 불가)")
            self.equs[name] = (ops[1], lineno)
            return sec

        # ── 여기부터는 현재 영역에 바이트를 놓는 지시어 ──
        if mn == ".align":
            if len(ops) != 1:
                raise AsmError(".align 은 피연산자 1개 (.align k)")
            try:
                k = self.const_value(ops[0])
            except NotConstant:
                raise AsmError(".align 값은 상수여야 함") from None
            check_range(k, 0, 12, ".align 지수")
            a = 1 << k
            addr = self.base[sec] + loc[sec]
            pad = (a - addr % a) % a
            it = Item("align", sec, loc[sec], pad, lineno, raw, mn, ops)
            self.items.append(it)
            loc[sec] += pad
            return sec

        if mn == ".space":
            if len(ops) != 1:
                raise AsmError(".space 는 피연산자 1개 (.space n)")
            try:
                n = self.const_value(ops[0])
            except NotConstant:
                raise AsmError(".space 크기는 상수여야 함") from None
            check_range(n, 0, 1 << 24, ".space 크기")
            self.items.append(Item("space", sec, loc[sec], n, lineno, raw, mn, ops))
            loc[sec] += n
            return sec

        if sec == "bss":
            raise AsmError(f".bss 에는 값을 넣는 지시어 {mn} 를 쓸 수 없음 (.space 만 허용)")
        if not ops:
            raise AsmError(f"{mn} 뒤에 값이 필요함")

        if mn in (".byte", ".half", ".word"):
            unit = {".byte": 1, ".half": 2, ".word": 4}[mn]
            addr = loc[sec]
            if unit > 1 and addr % unit:
                self.warn(lineno, f"{mn} 가 {unit}의 배수가 아닌 주소에 놓임 (정렬 안 됨)")
            size = unit * len(ops)
        else:                                       # .ascii / .asciz
            size = 0
            for o in ops:
                size += len(parse_string(o)) + (1 if mn == ".asciz" else 0)
        self.items.append(Item("data", sec, loc[sec], size, lineno, raw, mn, ops))
        loc[sec] += size
        return sec

    # ── 배치 ─────────────────────────────────────────────────────────────────
    @staticmethod
    def align_up(v, a=SECTION_ALIGN):
        return (v + a - 1) // a * a

    def layout(self):
        """.align 이 절대 주소에 의존하므로 영역 시작 주소가 바뀌지 않을 때까지 반복."""
        for _ in range(8):
            loc = self.pass1()
            text_end = TEXT_START + loc["text"]
            data_start = self.align_up(text_end)
            bss_start = self.align_up(data_start + loc["data"])
            new = {"text": TEXT_START, "data": data_start, "bss": bss_start}
            self.size = loc
            self.bss_end = self.align_up(bss_start + loc["bss"])
            if new == self.base:
                return
            self.base = new
        raise RuntimeError("배치가 수렴하지 않음")

    # ── Pass 2 ───────────────────────────────────────────────────────────────
    def pass2(self):
        for it in self.items:
            self.cur_pc = self.base[it.sec] + it.off
            try:
                if it.kind == "insn":
                    words = self.encode(it.mn, it.ops, self.cur_pc, it.size)
                    if 4 * len(words) != it.size:
                        raise AsmError(f"내부 오류: 크기 불일치 {it.size} vs {4*len(words)}")
                    it.words = words
                    it.data = b"".join(struct.pack("<I", w) for w, _ in words)
                elif it.kind in ("align", "space"):
                    it.data = bytes(it.size)
                elif it.kind == "data":
                    it.data = self.encode_data(it.mn, it.ops)
                    if len(it.data) != it.size:
                        raise AsmError("내부 오류: 데이터 크기 불일치")
            except AsmError as e:
                self.error(it.lineno, str(e))
                it.data = bytes(it.size)
        for g in sorted(self.globls):
            if g not in self.labels and g not in self.equs and not self.predefined_name(g):
                self.warn(0, f".globl 로 표시한 '{g}' 가 정의되지 않음")

    def encode_data(self, mn, ops):
        out = bytearray()
        if mn in (".ascii", ".asciz"):
            for o in ops:
                out += parse_string(o)
                if mn == ".asciz":
                    out.append(0)
            return bytes(out)
        for o in ops:
            v = self.value(o)
            if mn == ".byte":
                check_range(v, -128, 255, ".byte 값")
                out += struct.pack("<B", v & 0xFF)
            elif mn == ".half":
                check_range(v, -32768, 65535, ".half 값")
                out += struct.pack("<H", v & 0xFFFF)
            else:
                check_range(v, -(1 << 31), (1 << 32) - 1, ".word 값")
                out += struct.pack("<I", v & 0xFFFFFFFF)
        return bytes(out)

    # ── 피연산자 해석 도우미 ────────────────────────────────────────────────
    @staticmethod
    def reg(s):
        r = REGS.get(s.strip().lower())
        if r is None:
            raise AsmError(f"잘못된 레지스터 '{s.strip()}'")
        return r

    @staticmethod
    def is_reg(s):
        return s.strip().lower() in REGS

    def imm(self, s):
        return self.value(s)

    def mem(self, s):
        """'imm(rs1)' / '(rs1)' → (imm, rs1). imm 자리는 수식 가능."""
        s = s.strip()
        if not s.endswith(")"):
            raise AsmError(f"메모리 피연산자는 imm(rs1) 형식이어야 함: '{s}'")
        depth = 0
        for i in range(len(s) - 1, -1, -1):
            if s[i] == ")":
                depth += 1
            elif s[i] == "(":
                depth -= 1
                if depth == 0:
                    break
        else:
            raise AsmError(f"괄호가 맞지 않음: '{s}'")
        base = s[i + 1:-1]
        off = s[:i].strip()
        return (self.value(off) if off else 0), self.reg(base)

    def csr(self, s):
        s = s.strip()
        if s.lower() in CSRS:
            return CSRS[s.lower()]
        v = self.value(s)
        check_range(v, 0, 0xFFF, "CSR 번호")
        return v

    def target_offset(self, s, pc):
        """분기 · 점프 대상. 라벨(주소)이면 label − PC, 순수 숫자면 그 자체가 오프셋."""
        v, is_addr = self.eval(s, True)
        return v - pc if is_addr else v

    @staticmethod
    def nops(mn, ops, n):
        if len(ops) != n:
            raise AsmError(f"{mn} 는 피연산자 {n}개가 필요함 (받은 개수 {len(ops)})")

    # ── 디스어셈블 문자열 (리스팅용) ────────────────────────────────────────
    @staticmethod
    def rn(r):
        return ABI_NAMES[r]

    @staticmethod
    def csr_txt(c):
        return CSR_NAME_OF.get(c, f"0x{c:03x}")

    # ── 명령 인코딩 (가상 명령은 실제 명령 목록으로 확장) ────────────────────
    def encode(self, mn, ops, pc, size):
        R = self.reg
        rn = self.rn

        # ---------- 가상 명령 → 실제 명령 ----------
        if mn == "nop":
            self.nops(mn, ops, 0)
            return [self.real("addi", ["x0", "x0", "0"], pc)]
        if mn == "li":
            self.nops(mn, ops, 2)
            rd = R(ops[0])
            v = to_signed32(self.imm(ops[1]), "li 즉시값")
            if size == 4:
                return [(enc_i(v, 0, 0b000, rd, OP_IMM), f"addi {rn(rd)}, zero, {v}")]
            hi, lo = hi_lo(v)
            return [(enc_u(hi, rd, OP_LUI), f"lui {rn(rd)}, 0x{hi:x}"),
                    (enc_i(lo, rd, 0b000, rd, OP_IMM), f"addi {rn(rd)}, {rn(rd)}, {lo}")]
        if mn in ("la", "lla"):
            self.nops(mn, ops, 2)
            rd = R(ops[0])
            target = self.value(ops[1])
            delta = to_signed32(target - pc, "la 거리")
            hi, lo = hi_lo(delta)
            return [(enc_u(hi, rd, OP_AUIPC), f"auipc {rn(rd)}, 0x{hi:x}"),
                    (enc_i(lo, rd, 0b000, rd, OP_IMM), f"addi {rn(rd)}, {rn(rd)}, {lo}")]
        if mn == "mv":
            self.nops(mn, ops, 2)
            return [self.real("addi", [ops[0], ops[1], "0"], pc)]
        if mn == "not":
            self.nops(mn, ops, 2)
            return [self.real("xori", [ops[0], ops[1], "-1"], pc)]
        if mn == "neg":
            self.nops(mn, ops, 2)
            return [self.real("sub", [ops[0], "x0", ops[1]], pc)]
        if mn == "seqz":
            self.nops(mn, ops, 2)
            return [self.real("sltiu", [ops[0], ops[1], "1"], pc)]
        if mn == "snez":
            self.nops(mn, ops, 2)
            return [self.real("sltu", [ops[0], "x0", ops[1]], pc)]
        if mn == "sltz":
            self.nops(mn, ops, 2)
            return [self.real("slt", [ops[0], ops[1], "x0"], pc)]
        if mn == "sgtz":
            self.nops(mn, ops, 2)
            return [self.real("slt", [ops[0], "x0", ops[1]], pc)]
        if mn == "zext.b":
            self.nops(mn, ops, 2)
            return [self.real("andi", [ops[0], ops[1], "255"], pc)]
        if mn == "j":
            self.nops(mn, ops, 1)
            return [self.real("jal", ["x0", ops[0]], pc)]
        if mn == "tail":
            self.nops(mn, ops, 1)
            return [self.real("jal", ["x0", ops[0]], pc)]
        if mn == "call":
            self.nops(mn, ops, 1)
            return [self.real("jal", ["ra", ops[0]], pc)]
        if mn == "jal" and len(ops) == 1:
            return [self.real("jal", ["ra", ops[0]], pc)]
        if mn == "jr":
            self.nops(mn, ops, 1)
            return [self.real("jalr", ["x0", f"0({ops[0]})"], pc)]
        if mn == "jalr" and len(ops) == 1 and self.is_reg(ops[0]):
            return [self.real("jalr", ["ra", f"0({ops[0]})"], pc)]
        if mn == "ret":
            self.nops(mn, ops, 0)
            return [self.real("jalr", ["x0", "0(ra)"], pc)]
        if mn in ("beqz", "bnez"):
            self.nops(mn, ops, 2)
            return [self.real(mn[:3], [ops[0], "x0", ops[1]], pc)]
        if mn in ("bltz", "bgez"):
            self.nops(mn, ops, 2)
            return [self.real(mn[:3], [ops[0], "x0", ops[1]], pc)]
        if mn == "blez":
            self.nops(mn, ops, 2)
            return [self.real("bge", ["x0", ops[0], ops[1]], pc)]
        if mn == "bgtz":
            self.nops(mn, ops, 2)
            return [self.real("blt", ["x0", ops[0], ops[1]], pc)]
        if mn in ("bgt", "ble", "bgtu", "bleu"):
            self.nops(mn, ops, 3)
            real = {"bgt": "blt", "ble": "bge", "bgtu": "bltu", "bleu": "bgeu"}[mn]
            return [self.real(real, [ops[1], ops[0], ops[2]], pc)]
        if mn == "csrr":
            self.nops(mn, ops, 2)
            return [self.real("csrrs", [ops[0], ops[1], "x0"], pc)]
        if mn in ("csrw", "csrs", "csrc"):
            self.nops(mn, ops, 2)
            if self.is_reg(ops[1]):
                return [self.real("csrr" + mn[3], ["x0", ops[0], ops[1]], pc)]
            return [self.real("csrr" + mn[3] + "i", ["x0", ops[0], ops[1]], pc)]
        if mn in ("csrwi", "csrsi", "csrci"):
            self.nops(mn, ops, 2)
            return [self.real("csrr" + mn[3:], ["x0", ops[0], ops[1]], pc)]

        # ---------- 실제 명령 ----------
        return [self.real(mn, ops, pc)]

    def real(self, mn, ops, pc):
        """실제(하드웨어) 명령 하나 → (32비트 word, 확장된 명령 문자열)"""
        R, rn = self.reg, self.rn

        if mn in R_TYPE:
            self.nops(mn, ops, 3)
            if not self.is_reg(ops[2]) and mn in R_TO_I:     # add t0,t0,5 → addi
                return self.real(R_TO_I[mn], ops, pc)
            f7, f3 = R_TYPE[mn]
            rd, rs1, rs2 = R(ops[0]), R(ops[1]), R(ops[2])
            return enc_r(f7, rs2, rs1, f3, rd, OP_R), f"{mn} {rn(rd)}, {rn(rs1)}, {rn(rs2)}"

        if mn in I_ALU:
            self.nops(mn, ops, 3)
            rd, rs1, imm = R(ops[0]), R(ops[1]), self.imm(ops[2])
            return enc_i(imm, rs1, I_ALU[mn], rd, OP_IMM), f"{mn} {rn(rd)}, {rn(rs1)}, {imm}"

        if mn in I_SHIFT:
            self.nops(mn, ops, 3)
            rd, rs1, sh = R(ops[0]), R(ops[1]), self.imm(ops[2])
            check_range(sh, 0, 31, "shamt")
            f7, f3 = I_SHIFT[mn]
            return enc_r(f7, sh, rs1, f3, rd, OP_IMM), f"{mn} {rn(rd)}, {rn(rs1)}, {sh}"

        if mn in LOADS:
            self.nops(mn, ops, 2)
            rd = R(ops[0])
            imm, rs1 = self.mem(ops[1])
            return enc_i(imm, rs1, LOADS[mn], rd, OP_LOAD), f"{mn} {rn(rd)}, {imm}({rn(rs1)})"

        if mn in STORES:
            self.nops(mn, ops, 2)
            rs2 = R(ops[0])
            imm, rs1 = self.mem(ops[1])
            return enc_s(imm, rs2, rs1, STORES[mn], OP_STORE), f"{mn} {rn(rs2)}, {imm}({rn(rs1)})"

        if mn in BRANCHES:
            self.nops(mn, ops, 3)
            rs1, rs2 = R(ops[0]), R(ops[1])
            off = self.target_offset(ops[2], pc)
            return enc_b(off, rs2, rs1, BRANCHES[mn], OP_BRANCH), \
                f"{mn} {rn(rs1)}, {rn(rs2)}, {off:+d}  # → 0x{(pc + off) & 0xFFFFFFFF:08x}"

        if mn == "jal":
            self.nops(mn, ops, 2)
            rd = R(ops[0])
            off = self.target_offset(ops[1], pc)
            return enc_j(off, rd, OP_JAL), \
                f"jal {rn(rd)}, {off:+d}  # → 0x{(pc + off) & 0xFFFFFFFF:08x}"

        if mn == "jalr":
            # jalr rd, imm(rs1) | jalr rd, rs1, imm | jalr rd, rs1
            if len(ops) == 2 and "(" in ops[1]:
                rd = R(ops[0])
                imm, rs1 = self.mem(ops[1])
            elif len(ops) == 2:
                rd, rs1, imm = R(ops[0]), R(ops[1]), 0
            elif len(ops) == 3:
                rd, rs1, imm = R(ops[0]), R(ops[1]), self.imm(ops[2])
            else:
                raise AsmError("jalr 형식: jalr rd, imm(rs1)")
            return enc_i(imm, rs1, 0b000, rd, OP_JALR), f"jalr {rn(rd)}, {imm}({rn(rs1)})"

        if mn in ("lui", "auipc"):
            self.nops(mn, ops, 2)
            rd, imm = R(ops[0]), self.imm(ops[1])
            op = OP_LUI if mn == "lui" else OP_AUIPC
            return enc_u(imm, rd, op), f"{mn} {rn(rd)}, 0x{imm:x}"

        if mn in CSR_REG:
            self.nops(mn, ops, 3)
            rd, c, rs1 = R(ops[0]), self.csr(ops[1]), R(ops[2])
            # I-type 자리 재활용: imm[11:0] = CSR 번호 (부호 없는 12비트)
            return (c << 20) | (rs1 << 15) | (CSR_REG[mn] << 12) | (rd << 7) | OP_SYSTEM, \
                f"{mn} {rn(rd)}, {self.csr_txt(c)}, {rn(rs1)}"

        if mn in CSR_IMM:
            self.nops(mn, ops, 3)
            rd, c, u = R(ops[0]), self.csr(ops[1]), self.imm(ops[2])
            check_range(u, 0, 31, "CSR 5비트 상수(uimm5)")
            return (c << 20) | (u << 15) | (CSR_IMM[mn] << 12) | (rd << 7) | OP_SYSTEM, \
                f"{mn} {rn(rd)}, {self.csr_txt(c)}, {u}"

        if mn in FIXED:
            if ops:
                raise AsmError(f"{mn} 는 피연산자가 없음" +
                               (" (fence 는 인자 없이만 지원)" if mn == "fence" else ""))
            return FIXED[mn], mn

        raise AsmError(f"알 수 없는 명령 '{mn}'")

    # ── 전체 실행 ───────────────────────────────────────────────────────────
    def assemble(self):
        self.layout()
        if not self.errors:
            self.pass2()
        return not self.errors

    def section_bytes(self, sec):
        buf = bytearray(self.size[sec])
        for it in self.items:
            if it.sec == sec:
                buf[it.off:it.off + len(it.data)] = it.data
        return bytes(buf)

    def image(self):
        """text ‖ 0 패딩 ‖ data. .bss 는 포함하지 않는다."""
        text = self.section_bytes("text")
        data = self.section_bytes("data")
        if not data:
            return text
        pad = self.base["data"] - TEXT_START - len(text)
        return text + bytes(pad) + data

    # ── 리스팅 ───────────────────────────────────────────────────────────────
    def listing(self):
        out = []
        by_line = {}
        for it in self.items:
            by_line.setdefault(it.lineno, []).append(it)
        out.append(f"; rv32asm listing — {self.filename}")
        out.append(f"; text 0x{self.base['text']:08X}  size {self.size['text']}")
        out.append(f"; data 0x{self.base['data']:08X}  size {self.size['data']}")
        out.append(f"; bss  0x{self.base['bss']:08X}  size {self.size['bss']}"
                   f"  (_bss_end 0x{self.bss_end:08X})")
        out.append(";")
        out.append("; ADDR     CODE      EXPANDED                          | SOURCE")
        for lineno, raw in enumerate(self.lines, 1):
            src = raw.rstrip().expandtabs(8)
            its = by_line.get(lineno, [])
            if not its:
                out.append(f"{'':8} {'':8}  {'':34}| {src}")
                continue
            first = True
            for it in its:
                addr = self.base[it.sec] + it.off
                if it.kind == "insn":
                    for k, (w, txt) in enumerate(it.words):
                        s = src if first else ""
                        out.append(f"{addr + 4*k:08X} {w:08X}  {txt:34}| {s}")
                        first = False
                elif it.kind == "space" and it.sec == "bss":
                    out.append(f"{addr:08X} {'':8}  {'(.bss ' + str(it.size) + ' bytes)':34}| {src}")
                    first = False
                else:
                    data = it.data
                    if not data:
                        out.append(f"{addr:08X} {'':8}  {'':34}| {src if first else ''}")
                        first = False
                    shown = data if it.kind == "data" else data[:16]
                    for k in range(0, len(shown), 4):
                        chunk = shown[k:k + 4]
                        hexs = " ".join(f"{b:02X}" for b in chunk)
                        s = src if first else ""
                        out.append(f"{addr + k:08X} {hexs:<11} {'':33}| {s}")
                        first = False
                    if len(shown) < len(data):
                        out.append(f"{'':8} {'...':8}  {f'({len(data)} bytes of 0)':34}|")
        # 심볼 테이블
        out.append("")
        out.append("SYMBOLS")
        rows = []
        for name, (sec, off, _) in self.labels.items():
            rows.append((self.base[sec] + off, name,
                         f"{SEC_LETTER[sec]}{' G' if name in self.globls else ''}"))
        for name in self.equs:
            try:
                v = self.eval_equ(name, True)[0] & 0xFFFFFFFF
            except AsmError:
                continue
            rows.append((v, name, f"={' G' if name in self.globls else ''}"))
        pre = [("TEXT_START", TEXT_START, "= (predef)"),
               ("_data_start", self.base["data"], "D (predef)"),
               ("_bss_start", self.base["bss"], "B (predef)"),
               ("_bss_end", self.bss_end, "B (predef)"),
               ("_stack_top", STACK_TOP, "= (predef)")]
        for v, name, flag in sorted(rows, key=lambda r: (r[0], r[1])):
            out.append(f"  {name:<20} {v:08X} {flag}")
        for name, v, flag in pre:
            out.append(f"  {name:<20} {v:08X} {flag}")
        return "\n".join(out) + "\n"

    # ── ELF 포장 (CPUlator 로드용) ──────────────────────────────────────────
    def elf(self, image):
        return make_elf(image, TEXT_START, self.bss_end - TEXT_START,
                        self.elf_symbols())

    def elf_symbols(self):
        syms = []
        for name, (sec, off, _) in self.labels.items():
            syms.append((name, self.base[sec] + off, name in self.globls))
        return sorted(syms, key=lambda s: s[1])


# 알려진 이름 (Pass 1 에서 '알 수 없는 명령' 을 바로 잡기 위해)
PSEUDO = {"nop", "li", "la", "lla", "mv", "not", "neg", "seqz", "snez", "sltz", "sgtz",
          "zext.b", "j", "jr", "call", "tail", "ret", "beqz", "bnez", "bltz", "bgez",
          "blez", "bgtz", "bgt", "ble", "bgtu", "bleu", "csrr", "csrw", "csrs", "csrc",
          "csrwi", "csrsi", "csrci"}
KNOWN_MNEMONICS = (set(R_TYPE) | set(I_ALU) | set(I_SHIFT) | set(LOADS) | set(STORES)
                   | set(BRANCHES) | set(CSR_REG) | set(CSR_IMM) | set(FIXED)
                   | {"jal", "jalr", "lui", "auipc"} | PSEUDO)


# ─────────────────────────────────────────────────────────────────────────────
# 7. 최소 ELF32 (실행 파일 1개 PT_LOAD + .text 섹션 + 심볼 테이블)
#    .bin 의 바이트를 그대로 담는다. CPUlator 는 raw binary 를 못 읽으므로 필요.
# ─────────────────────────────────────────────────────────────────────────────

def make_elf(image, load_addr, memsz, symbols):
    EHDR, PHDR, SHDR = 52, 32, 40
    # 문자열 테이블
    shstr = b"\0.text\0.symtab\0.strtab\0.shstrtab\0"
    sh_name = {".text": 1, ".symtab": 7, ".strtab": 15, ".shstrtab": 23}
    strtab = bytearray(b"\0")
    symtab = bytearray(16)                                  # 0번 심볼(빈 것)
    locals_, globals_ = [s for s in symbols if not s[2]], [s for s in symbols if s[2]]
    for name, addr, is_g in locals_ + globals_:
        idx = len(strtab)
        strtab += name.encode() + b"\0"
        info = (1 if is_g else 0) << 4                      # STB_LOCAL/GLOBAL, STT_NOTYPE
        symtab += struct.pack("<IIIBBH", idx, addr, 0, info, 0, 1)   # shndx=1 (.text)
    first_global = 1 + len(locals_)

    off_img = EHDR + PHDR
    off_img = (off_img + 15) // 16 * 16
    off_sym = off_img + len(image)
    off_sym = (off_sym + 3) // 4 * 4
    off_str = off_sym + len(symtab)
    off_shs = off_str + len(strtab)
    off_sh = (off_shs + len(shstr) + 3) // 4 * 4

    ehdr = struct.pack("<4sBBBBB7sHHIIIIIHHHHHH",
                       b"\x7fELF", 1, 1, 1, 0, 0, b"\0" * 7,
                       2, 243, 1, load_addr, EHDR, off_sh, 0,   # ET_EXEC, EM_RISCV
                       EHDR, PHDR, 1, SHDR, 5, 4)
    phdr = struct.pack("<IIIIIIII", 1, off_img, load_addr, load_addr,
                       len(image), max(memsz, len(image)), 7, 4)     # PT_LOAD, RWX
    sh = bytearray(SHDR)                                              # null 섹션
    sh += struct.pack("<IIIIIIIIII", sh_name[".text"], 1, 7, load_addr, off_img,
                      len(image), 0, 0, 4, 0)                         # PROGBITS, AWX
    sh += struct.pack("<IIIIIIIIII", sh_name[".symtab"], 2, 0, 0, off_sym,
                      len(symtab), 3, first_global, 4, 16)
    sh += struct.pack("<IIIIIIIIII", sh_name[".strtab"], 3, 0, 0, off_str,
                      len(strtab), 0, 0, 1, 0)
    sh += struct.pack("<IIIIIIIIII", sh_name[".shstrtab"], 3, 0, 0, off_shs,
                      len(shstr), 0, 0, 1, 0)

    f = bytearray(ehdr + phdr)
    f += bytes(off_img - len(f)) + image
    f += bytes(off_sym - len(f)) + symtab + strtab + shstr
    f += bytes(off_sh - len(f)) + sh
    return bytes(f)


# ─────────────────────────────────────────────────────────────────────────────
# 8. 명령줄
# ─────────────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(description="최소 기능 RV32IM 어셈블러")
    ap.add_argument("source", help="입력 어셈블리 파일 (prog.s)")
    ap.add_argument("-o", "--output", help="출력 .bin 경로 (기본: 입력이름.bin)")
    ap.add_argument("--lst", help="리스팅 경로 (기본: 입력이름.lst)")
    ap.add_argument("--no-lst", action="store_true", help="리스팅을 만들지 않음")
    ap.add_argument("--elf", nargs="?", const=True, default=None,
                    help="CPUlator 로드용 ELF 도 만든다 (경로 생략 시 입력이름.elf)")
    args = ap.parse_args(argv)

    with open(args.source, encoding="utf-8") as f:
        src = f.read()
    stem = os.path.splitext(args.source)[0]
    out_bin = args.output or stem + ".bin"
    out_lst = args.lst or os.path.splitext(out_bin)[0] + ".lst"

    asm = Assembler(src, os.path.basename(args.source))
    ok = asm.assemble()

    for ln, msg in asm.warnings:
        print(asm.fmt(ln, "경고", msg) if ln else f"{asm.filename}: 경고: {msg}",
              file=sys.stderr)
    if not ok:
        for ln, msg in sorted(asm.errors):
            print(asm.fmt(ln, "오류", msg), file=sys.stderr)
        print(f"{len(asm.errors)}개 오류 — {out_bin} 를 만들지 않았음", file=sys.stderr)
        return 1

    img = asm.image()
    with open(out_bin, "wb") as f:
        f.write(img)
    if not args.no_lst:
        with open(out_lst, "w", encoding="utf-8") as f:
            f.write(asm.listing())
    if args.elf:
        out_elf = args.elf if isinstance(args.elf, str) else os.path.splitext(out_bin)[0] + ".elf"
        with open(out_elf, "wb") as f:
            f.write(asm.elf(img))
    print(f"{out_bin}: {len(img)} bytes  (text {asm.size['text']} @0x{asm.base['text']:X}, "
          f"data {asm.size['data']} @0x{asm.base['data']:X}, "
          f"bss {asm.size['bss']} @0x{asm.base['bss']:X})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
