#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_tests.py — rv32asm 검증 스크립트

  [A] 실제 명령 56개: 무작위 피연산자 + 경계값으로 llvm-mc 와 인코딩 비교
  [B] 가상 명령: llvm-mc 와 확장 결과 비교 (확장 방식이 같은 것)
  [C] li : 값 경계 사례마다 lui/addi 를 다시 계산해 원래 값이 나오는지
  [D] la : 앞/뒤, 가까운/먼 라벨마다 auipc+addi 가 정확한 주소가 되는지
  [E] 데이터 지시어: llvm-mc 가 만든 .data 바이트와 비교
  [F] PDF 에 정답이 적힌 값 (sw, beq, 리스팅 예제 전체)
  [G] 오류 처리: 반드시 잡아야 하는 오류들 + 오류 시 .bin 미생성
  [H] 시뮬레이터 실행: 프로그램을 실제로 돌려 결과 확인
  [I] 프로그램 단위 교차 검증: examples/*.s 의 모든 명령을 llvm-mc 로 다시 인코딩

실행:  python3 tests/run_tests.py           (llvm-mc 가 없으면 A,B,E,I 는 건너뜀)
"""

import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import rv32asm                      # noqa: E402
from rv32asm import Assembler       # noqa: E402
from rv32sim import Sim             # noqa: E402

LLVM_MC = shutil.which("llvm-mc")
OBJCOPY = shutil.which("llvm-objcopy")
MATTR = "+m,+zicsr"

passed = failed = 0
fail_msgs = []


def check(cond, msg):
    global passed, failed
    if cond:
        passed += 1
    else:
        failed += 1
        fail_msgs.append(msg)


def asm_words(src):
    """소스를 어셈블해 (text 의 32비트 word 리스트, Assembler) 를 돌려준다."""
    a = Assembler(src, "t.s")
    ok = a.assemble()
    if not ok:
        raise AssertionError("어셈블 실패: " + "; ".join(m for _, m in a.errors))
    text = a.section_bytes("text")
    return [struct.unpack_from("<I", text, i)[0] for i in range(0, len(text), 4)], a


def llvm_encode_lines(lines):
    """각 줄을 llvm-mc 로 인코딩 → 줄마다 word 리스트"""
    src = "\n".join(lines) + "\n"
    r = subprocess.run([LLVM_MC, "--triple=riscv32", f"-mattr={MATTR}",
                        "-riscv-no-aliases", "-show-encoding"],
                       input=src, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[:2000])
    out = []
    for ln in r.stdout.splitlines():
        m = re.search(r"encoding: \[([^\]]*)\]", ln)
        if m:
            bs = [int(x, 16) for x in m.group(1).split(",")]
            out.append(int.from_bytes(bytes(bs), "little"))
    return out


# ─────────────────────────────────────────────────────────────────────────────
REG_NAMES = [f"x{i}" for i in range(32)] + rv32asm.ABI_NAMES + ["fp"]
rng = random.Random(20261129)


def rr():
    return rng.choice(REG_NAMES)


def rimm(lo, hi, edges=()):
    if edges and rng.random() < 0.3:
        return rng.choice(edges)
    return rng.randint(lo, hi)


def gen_real_lines(n_each=40):
    lines = []
    I12 = (-2048, 2047, 0, -1, 1, 2046, -2047)
    for _ in range(n_each):
        for mn in rv32asm.R_TYPE:
            lines.append(f"{mn} {rr()}, {rr()}, {rr()}")
        for mn in rv32asm.I_ALU:
            lines.append(f"{mn} {rr()}, {rr()}, {rimm(-2048, 2047, I12)}")
        for mn in rv32asm.I_SHIFT:
            lines.append(f"{mn} {rr()}, {rr()}, {rimm(0, 31, (0, 31))}")
        for mn in rv32asm.LOADS:
            lines.append(f"{mn} {rr()}, {rimm(-2048, 2047, I12)}({rr()})")
        for mn in rv32asm.STORES:
            lines.append(f"{mn} {rr()}, {rimm(-2048, 2047, I12)}({rr()})")
        for mn in rv32asm.BRANCHES:
            off = rimm(-2048, 2047, (-2048, 2047, 0, 1, -1)) * 2
            lines.append(f"{mn} {rr()}, {rr()}, {off}")
        off = rimm(-(1 << 19), (1 << 19) - 1, (-(1 << 19), (1 << 19) - 1, 0, 1, -1)) * 2
        lines.append(f"jal {rr()}, {off}")
        lines.append(f"jalr {rr()}, {rimm(-2048, 2047, I12)}({rr()})")
        lines.append(f"lui {rr()}, {rimm(0, 0xFFFFF, (0, 0xFFFFF, 1))}")
        lines.append(f"auipc {rr()}, {rimm(0, 0xFFFFF, (0, 0xFFFFF, 1))}")
        csr = rng.choice(list(rv32asm.CSRS) + ["0x7c0", "0xfff", "0"])
        for mn in rv32asm.CSR_REG:
            lines.append(f"{mn} {rr()}, {csr}, {rr()}")
        for mn in rv32asm.CSR_IMM:
            lines.append(f"{mn} {rr()}, {csr}, {rimm(0, 31, (0, 31))}")
    for mn in rv32asm.FIXED:
        lines.append(mn)
    return lines


def test_A_real():
    lines = gen_real_lines()
    ref = llvm_encode_lines(lines)
    check(len(ref) == len(lines), f"[A] llvm-mc 줄 수 불일치 {len(ref)} vs {len(lines)}")
    mine = []
    for ln in lines:
        w, _ = asm_words(ln)
        mine.append(w[0])
    bad = [(ln, m, r) for ln, m, r in zip(lines, mine, ref) if m != r]
    for ln, m, r in bad[:10]:
        fail_msgs.append(f"[A] {ln}: mine {m:08x} llvm {r:08x}")
    check(not bad, f"[A] 실제 명령 {len(bad)}/{len(lines)} 개 불일치")
    mnems = {ln.split()[0] for ln in lines}
    print(f"  [A] 실제 명령 {len(mnems)}종 × 무작위 피연산자 {len(lines)}줄 비교 → 불일치 {len(bad)}")


def test_B_pseudo():
    # (내 어셈블러에 줄 소스, llvm-mc 에 줄 같은 의미의 소스)
    cases = []
    for _ in range(20):
        a, b, c = rr(), rr(), rr()
        off = rng.randint(-2048, 2047) * 2
        joff = rng.randint(-(1 << 19), (1 << 19) - 1) * 2
        csr = rng.choice(list(rv32asm.CSRS))
        u = rng.randint(0, 31)
        cases += [
            (f"mv {a}, {b}", f"addi {a}, {b}, 0"),
            (f"not {a}, {b}", f"xori {a}, {b}, -1"),
            (f"neg {a}, {b}", f"sub {a}, x0, {b}"),
            (f"seqz {a}, {b}", f"sltiu {a}, {b}, 1"),
            (f"snez {a}, {b}", f"sltu {a}, x0, {b}"),
            (f"sltz {a}, {b}", f"slt {a}, {b}, x0"),
            (f"sgtz {a}, {b}", f"slt {a}, x0, {b}"),
            (f"zext.b {a}, {b}", f"andi {a}, {b}, 255"),
            (f"j {joff}", f"jal x0, {joff}"),
            (f"tail {joff}", f"jal x0, {joff}"),
            (f"call {joff}", f"jal ra, {joff}"),
            (f"jal {joff}", f"jal ra, {joff}"),
            (f"jr {a}", f"jalr x0, 0({a})"),
            (f"jalr {a}", f"jalr ra, 0({a})"),
            (f"jalr {a}, {b}, {off // 2}", f"jalr {a}, {off // 2}({b})"),
            ("ret", "jalr x0, 0(ra)"),
            ("nop", "addi x0, x0, 0"),
            (f"beqz {a}, {off}", f"beq {a}, x0, {off}"),
            (f"bnez {a}, {off}", f"bne {a}, x0, {off}"),
            (f"bltz {a}, {off}", f"blt {a}, x0, {off}"),
            (f"bgez {a}, {off}", f"bge {a}, x0, {off}"),
            (f"blez {a}, {off}", f"bge x0, {a}, {off}"),
            (f"bgtz {a}, {off}", f"blt x0, {a}, {off}"),
            (f"bgt {a}, {b}, {off}", f"blt {b}, {a}, {off}"),
            (f"ble {a}, {b}, {off}", f"bge {b}, {a}, {off}"),
            (f"bgtu {a}, {b}, {off}", f"bltu {b}, {a}, {off}"),
            (f"bleu {a}, {b}, {off}", f"bgeu {b}, {a}, {off}"),
            (f"csrr {a}, {csr}", f"csrrs {a}, {csr}, x0"),
            (f"csrw {csr}, {a}", f"csrrw x0, {csr}, {a}"),
            (f"csrs {csr}, {a}", f"csrrs x0, {csr}, {a}"),
            (f"csrc {csr}, {a}", f"csrrc x0, {csr}, {a}"),
            (f"csrw {csr}, {u}", f"csrrwi x0, {csr}, {u}"),
            (f"csrs {csr}, {u}", f"csrrsi x0, {csr}, {u}"),
            (f"csrwi {csr}, {u}", f"csrrwi x0, {csr}, {u}"),
            (f"csrsi {csr}, {u}", f"csrrsi x0, {csr}, {u}"),
            (f"csrci {csr}, {u}", f"csrrci x0, {csr}, {u}"),
            (f"add {a}, {b}, {off // 2}", f"addi {a}, {b}, {off // 2}"),
            (f"and {a}, {b}, {off // 2}", f"andi {a}, {b}, {off // 2}"),
            (f"lw {a}, ({b})", f"lw {a}, 0({b})"),
        ]
    ref = llvm_encode_lines([r for _, r in cases])
    bad = []
    for (m_src, r_src), r in zip(cases, ref):
        w, _ = asm_words(m_src)
        if w != [r]:
            bad.append((m_src, w, r))
    for m_src, w, r in bad[:10]:
        fail_msgs.append(f"[B] {m_src}: mine {[hex(x) for x in w]} llvm {r:08x}")
    check(not bad and len(ref) == len(cases), f"[B] 가상 명령 {len(bad)}개 불일치")
    kinds = {c[0].split()[0] for c in cases}
    print(f"  [B] 가상 명령·별칭 {len(kinds)}종 {len(cases)}줄 비교 → 불일치 {len(bad)}")


def exec_lui_addi(words, pc=0x10000):
    """lui/auipc(+addi) 또는 addi 한 개를 계산해 rd 에 들어갈 값을 돌려준다."""
    v = 0
    for w in words:
        op = w & 0x7F
        if op == 0x37:
            v = w & 0xFFFFF000
        elif op == 0x17:
            v = (pc + (w & 0xFFFFF000)) & 0xFFFFFFFF
        elif op == 0x13:
            rs1 = (w >> 15) & 31
            base = 0 if rs1 == 0 else v
            v = (base + rv32asm.sext(w >> 20, 12)) & 0xFFFFFFFF
    return v


def test_C_li():
    vals = [0, 1, -1, 2047, 2048, -2048, -2049, 0x7FF, 0x800, 0xFFF, 0x1000,
            0x7FFFF7FF, 0x7FFFF800, 0x7FFFFFFF, 0x80000000, 0x80000800, 0xFFFFF800,
            0xFFFFF7FF, 0xFFFFFFFF, -0x80000000, 0x12345FFF, 0xFF200000, 0xFF201000,
            0x40000, 200000, 0xDEADBEEF]
    vals += [rng.randint(-(1 << 31), (1 << 32) - 1) for _ in range(300)]
    bad = 0
    for v in vals:
        w, _ = asm_words(f"li t0, {v}")
        sv = rv32asm.sext(v, 32)
        exp_n = 1 if -2048 <= sv <= 2047 else 2
        got = exec_lui_addi(w)
        if got != v & 0xFFFFFFFF or len(w) != exp_n:
            bad += 1
            fail_msgs.append(f"[C] li {v:#x}: {len(w)}개, 결과 {got:#x}")
    check(bad == 0, f"[C] li {bad}개 오류")
    # PDF 예시: li t0, 0x12345FFF → lui 0x12346 + addi -1
    w, _ = asm_words("li t0, 0x12345FFF")
    check(w[0] >> 12 == 0x12346 and rv32asm.sext(w[1] >> 20, 12) == -1,
          "[C] PDF li 예시 (hi=0x12346, lo=-1)")
    # 라벨/주소를 쓰는 li 는 항상 2명령 (Pass 1 에서 값을 모르므로)
    w, _ = asm_words("li t0, here\nhere: nop")
    check(len(w) == 3 and exec_lui_addi(w[:2]) == 0x10008, "[C] li 라벨 → 2명령, 주소 0x10008")
    print(f"  [C] li 값 {len(vals)}개 (경계값 포함) → 오류 {bad}")


def test_D_la():
    bad = 0
    cases = 0
    for gap in [0, 4, 0x7F0, 0x7FC, 0x800, 0x804, 0xFF0, 0x1000, 0x12340, 0x2FFF0]:
        for before in (False, True):
            if before:
                src = f"j start\ntarget: .word 7\n.space {gap}\nstart: la a0, target\nnop\n"
                if gap % 4:
                    continue
            else:
                src = f"la a0, target\n.space {gap}\ntarget: .word 7\n"
            w, a = asm_words(src)
            sec, off, _ = a.labels["target"]
            target = a.base[sec] + off
            la_pc = a.base["text"] + [it.off for it in a.items if it.mn == "la"][0]
            idx = (la_pc - a.base["text"]) // 4
            got = exec_lui_addi(w[idx:idx + 2], la_pc)
            cases += 1
            if got != target:
                bad += 1
                fail_msgs.append(f"[D] la gap={gap} before={before}: {got:#x} != {target:#x}")
    # .data 영역 라벨, 미리 정의된 심볼
    w, a = asm_words("la a0, msg\nla a1, _bss_end\nla a2, _data_start\n.data\nmsg: .asciz \"hi\"\n.bss\nbuf: .space 100\n")
    check(exec_lui_addi(w[0:2], 0x10000) == a.base["data"], "[D] la .data 라벨")
    check(exec_lui_addi(w[2:4], 0x10008) == a.bss_end, "[D] la _bss_end")
    check(exec_lui_addi(w[4:6], 0x10010) == a.base["data"], "[D] la _data_start")
    check(bad == 0, f"[D] la {bad}개 오류")
    print(f"  [D] la 거리/방향 {cases}가지 + 영역·미리정의 심볼 → 오류 {bad}")


def test_E_data():
    body = r"""
    .byte 1, 2, 255, -128, 'A', '\n', 0x7f
    .align 2
    .half 100, 250, -1, 65535, -32768
    .align 2
    .word 0, 1, -1, 0x12345678, 0xFFFFFFFF, -2147483648
    .ascii "rtos", "a\tb\\c\"d\x41\101"
    .asciz "hello\n", ""
    .space 5
    .align 4
    .byte (1 << 3) | 2, 10 * 3 / 4, -'a' + 'z', ~0 & 0xff, 7 % 3
    .word 0x80000000 | 16, (2 + 3) * 4 - 1
"""
    src = "    .data\n" + body
    _, a = asm_words(src)
    mine = a.section_bytes("data")
    with tempfile.TemporaryDirectory() as td:
        sp, op, bp = (os.path.join(td, n) for n in ("d.s", "d.o", "d.bin"))
        with open(sp, "w") as f:
            f.write(src)
        r = subprocess.run([LLVM_MC, "--triple=riscv32", f"-mattr={MATTR}",
                            "-filetype=obj", sp, "-o", op], capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(r.stderr)
        subprocess.run([OBJCOPY, "-O", "binary", "--only-section=.data", op, bp], check=True)
        ref = open(bp, "rb").read()
    check(mine == ref, f"[E] 데이터 지시어 불일치\n mine {mine.hex()}\n llvm {ref.hex()}")
    print(f"  [E] 데이터 지시어·수식·이스케이프 {len(ref)}바이트 → {'일치' if mine == ref else '불일치'}")


def test_F_pdf():
    w, _ = asm_words("sw t0, 8(sp)")
    check(w == [0x00512423], f"[F] sw t0,8(sp) = {w[0]:08x}")
    w, _ = asm_words("beq a0, a1, +8")
    check(w == [0x00B50463], f"[F] beq a0,a1,+8 = {w[0]:08x}")
    w, _ = asm_words("nop\nmret\nwfi\necall\nebreak\nfence")
    check(w == [0x13, 0x30200073, 0x10500073, 0x73, 0x00100073, 0x0FF0000F], "[F] 고정 인코딩")
    src = open(os.path.join(ROOT, "examples", "pdf_listing.s"), encoding="utf-8").read()
    w, a = asm_words(src)
    expect = [0x00040137, 0x00010113, 0xFF2002B7, 0x00028293, 0x00000317, 0x02030313,
              0x00032383, 0x00138393, 0x00732023, 0x0072A023, 0xFF1FF06F]
    check(w == expect, "[F] PDF 리스팅 예제 기계어")
    check(a.labels["count"][1] + a.base["data"] == 0x10030, "[F] count = 0x10030")
    img = a.image()
    check(len(img) == 0x34 and img[0x2C:0x30] == b"\0" * 4, "[F] .bin 길이·패딩")
    print("  [F] PDF 정답 값 (sw/beq/고정 인코딩/리스팅 11줄/배치) 확인")


ERROR_CASES = [
    ("j nowhere", "미정의 심볼"),
    ("loop: nop\nloop: nop", "중복"),
    ("addi t0, t0, 5000", "범위 초과"),
    ("lw t0, 4096(sp)", "범위 초과"),
    ("addi t0, t0, -2049", "범위 초과"),
    ("slli t0, t0, 32", "shamt"),
    ("beq a0, a1, far\n.space 4096\nfar: nop", "분기 거리"),
    ("beq a0, a1, 3", "홀수"),
    ("jal ra, 1048576", "jal 거리"),
    ("add t0, t1", "피연산자 3개"),
    ("lw x32, 0(sp)", "잘못된 레지스터"),
    ("add t0, t1, q9", "미정의 심볼"),
    ("fadd.s f0, f1, f2", "알 수 없는 명령"),
    (".section .rodata", "지원하지 않는 지시어"),
    (".bss\n.word 1", ".bss"),
    (".bss\nnop", ".bss"),
    (".equ A, 1\n.equ A, 2", "재정의"),
    (".byte 256", ".byte 값"),
    (".half 70000", ".half 값"),
    ("li t0, 0x100000000", "li 즉시값"),
    ("lui t0, 0x100000", "20비트"),
    ("csrrwi t0, mstatus, 32", "uimm5"),
    ("csrrw t0, 0x1000, t1", "CSR 번호"),
    (".byte 1\nnop", "4의 배수"),
    ("li t0, 1 +", "수식"),
    (".ascii \"abc", "문자열"),
    ("lw t0, 0", "imm(rs1)"),
    ("fence rw, rw", "피연산자가 없음"),
    (".equ X, X + 1\nli t0, X", "자기 자신"),
    ("li t0, sp", "레지스터"),
]


def test_G_errors():
    bad = 0
    for src, needle in ERROR_CASES:
        a = Assembler(src, "e.s")
        ok = a.assemble()
        msgs = " | ".join(m for _, m in a.errors)
        if ok or needle not in msgs:
            bad += 1
            fail_msgs.append(f"[G] {src!r}: 기대 '{needle}', 실제 '{msgs or '오류 없음'}'")
    check(bad == 0, f"[G] 오류 처리 {bad}개 실패")
    # 오류 시 .bin 미생성 + 줄 번호 표시
    with tempfile.TemporaryDirectory() as td:
        sp = os.path.join(td, "bad.s")
        with open(sp, "w") as f:
            f.write("nop\n  j nowhere\n")
        import io, contextlib
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = rv32asm.main([sp])
        check(rc == 1 and not os.path.exists(os.path.join(td, "bad.bin")),
              "[G] 오류가 있으면 .bin 을 만들지 않아야 함")
        check("bad.s:2:" in err.getvalue(), "[G] 오류 메시지에 줄 번호")
    print(f"  [G] 오류 사례 {len(ERROR_CASES)}개 + .bin 미생성 확인 → 실패 {bad}")


def run_prog(src, **kw):
    _, a = asm_words(src)
    s = Sim(a.image())
    return s, a, s.run(**kw)


def test_H_sim():
    # 1) PDF 스위치 → LED 예제: SW 값을 LEDR 에 쓰고, count 가 증가하는지
    src = open(os.path.join(ROOT, "examples", "pdf_switch_led.s"), encoding="utf-8").read()
    _, a = asm_words(src)
    s = Sim(a.image())
    s.mmio_values[0xFF200040] = 0x2A5
    s.run(max_steps=200)
    led_writes = [v for op, ad, v in s.mmio_log if op == "w" and ad == 0xFF200000]
    count_addr = a.base["data"] + a.labels["count"][1]
    count = s.load(count_addr, 4)
    check(led_writes and all(v == 0x2A5 for v in led_writes), "[H] LEDR ← SW")
    check(count >= 10 and abs(count - len(led_writes)) <= 1, f"[H] count 증가 ({count})")
    check(s.x[2] == 0x40000, "[H] sp = _stack_top")

    # 2) 종합 연산 프로그램: 결과를 레지스터에 남기고 ecall 로 멈춘다
    src2 = open(os.path.join(HERE, "progs", "selftest.s"), encoding="utf-8").read()
    s2, a2, why = run_prog(src2, max_steps=100000)
    check(why == "ecall", f"[H] selftest 가 ecall 로 끝나야 함 ({why})")
    check(s2.x[10] == 0x600D, f"[H] selftest a0=0x{s2.x[10]:x} (0x600D 기대, 실패 번호 a1={s2.x[11]})")
    print(f"  [H] 시뮬레이터: 스위치→LED (LED 쓰기 {len(led_writes)}회, count={count}), "
          f"selftest a0=0x{s2.x[10]:X} ({s2.steps} steps)")


def flatten(a):
    """어셈블 결과의 각 명령을 '확장된 실제 명령 (숫자 오프셋)' 텍스트로 → llvm-mc 입력"""
    lines, words = [], []
    for it in a.items:
        if it.kind != "insn":
            continue
        for w, txt in it.words:
            t = txt.split("#")[0].strip()
            lines.append(t)
            words.append(w)
    return lines, words


def test_I_programs():
    files = sorted(f for f in os.listdir(os.path.join(ROOT, "examples")) if f.endswith(".s"))
    files += ["../tests/progs/selftest.s"]
    total = bad_total = 0
    for fn in files:
        path = os.path.join(ROOT, "examples", fn)
        a = Assembler(open(path, encoding="utf-8").read(), fn)
        if not a.assemble():
            check(False, f"[I] {fn} 어셈블 실패: {a.errors[:3]}")
            continue
        lines, words = flatten(a)
        ref = llvm_encode_lines(lines)
        bad = [(l, w, r) for l, w, r in zip(lines, words, ref) if w != r]
        if len(ref) != len(lines):
            bad.append(("줄 수", len(ref), len(lines)))
        for x in bad[:5]:
            fail_msgs.append(f"[I] {fn}: {x}")
        total += len(lines)
        bad_total += len(bad)
        check(not bad, f"[I] {fn}: {len(bad)}개 불일치")
        print(f"  [I] {fn:28} 명령 {len(lines):4}개 → 불일치 {len(bad)}")
    return total, bad_total


def main():
    print("rv32asm 검증")
    tests = [test_C_li, test_D_la, test_F_pdf, test_G_errors, test_H_sim]
    if LLVM_MC and OBJCOPY:
        tests = [test_A_real, test_B_pseudo] + tests + [test_E_data, test_I_programs]
    else:
        print("  (llvm-mc 없음: A, B, E, I 건너뜀)")
    for t in tests:
        try:
            t()
        except Exception as e:                       # noqa: BLE001
            check(False, f"{t.__name__} 예외: {e!r}")
    print(f"\n통과 {passed}, 실패 {failed}")
    for m in fail_msgs:
        print("  ✗", m)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
