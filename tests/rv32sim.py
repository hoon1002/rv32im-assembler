#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rv32sim.py — 검증용 아주 작은 RV32IM 명령어 시뮬레이터

어셈블러가 만든 .bin 을 0x00010000 에 올리고 PC = 0x10000 에서 실행한다.
인코딩을 '다시 해석'해 실제로 동작하는지 보는 용도 (CPUlator 를 대신하지 않음).
  - RV32I + M + Zicsr(CSR 은 단순 저장소) + mret
  - MMIO: 0xFF200000 이상 주소의 읽기/쓰기는 콜백(mmio_read/mmio_write)으로 넘긴다
  - 인터럽트는 흉내 내지 않는다
"""

import struct

MASK = 0xFFFFFFFF


def sx(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


class Sim:
    def __init__(self, image, base=0x10000, mem_size=0x40000):
        self.mem = bytearray(mem_size)
        self.mem[base:base + len(image)] = image
        self.pc = base
        self.x = [0] * 32
        self.csr = {}
        self.mmio_log = []           # (op, addr, value)
        self.mmio_values = {}        # addr → 읽을 때 돌려줄 값
        self.steps = 0

    # ── 메모리 ──
    def load(self, addr, n):
        addr &= MASK
        if addr >= 0xFF200000:
            v = self.mmio_values.get(addr, 0)
            self.mmio_log.append(("r", addr, v))
            return v & ((1 << (8 * n)) - 1)
        if addr + n > len(self.mem):
            raise RuntimeError(f"메모리 범위 밖 읽기 0x{addr:08x}")
        return int.from_bytes(self.mem[addr:addr + n], "little")

    def store(self, addr, n, v):
        addr &= MASK
        v &= (1 << (8 * n)) - 1
        if addr >= 0xFF200000:
            self.mmio_log.append(("w", addr, v))
            return
        if addr + n > len(self.mem):
            raise RuntimeError(f"메모리 범위 밖 쓰기 0x{addr:08x}")
        self.mem[addr:addr + n] = v.to_bytes(n, "little")

    def setr(self, rd, v):
        if rd:
            self.x[rd] = v & MASK

    # ── 한 명령 실행 ──
    def step(self):
        ins = self.load(self.pc, 4)
        op = ins & 0x7F
        rd = (ins >> 7) & 31
        f3 = (ins >> 12) & 7
        rs1 = (ins >> 15) & 31
        rs2 = (ins >> 20) & 31
        f7 = ins >> 25
        a, b = self.x[rs1], self.x[rs2]
        sa, sb = sx(a, 32), sx(b, 32)
        imm_i = sx(ins >> 20, 12)
        npc = self.pc + 4

        if op == 0x37:                                   # lui
            self.setr(rd, ins & 0xFFFFF000)
        elif op == 0x17:                                 # auipc
            self.setr(rd, self.pc + (ins & 0xFFFFF000))
        elif op == 0x6F:                                 # jal
            off = sx(((ins >> 31) << 20) | (((ins >> 12) & 0xFF) << 12)
                     | (((ins >> 20) & 1) << 11) | (((ins >> 21) & 0x3FF) << 1), 21)
            self.setr(rd, npc)
            npc = self.pc + off
        elif op == 0x67:                                 # jalr
            t = (a + imm_i) & ~1
            self.setr(rd, npc)
            npc = t
        elif op == 0x63:                                 # branch
            off = sx(((ins >> 31) << 12) | (((ins >> 7) & 1) << 11)
                     | (((ins >> 25) & 0x3F) << 5) | (((ins >> 8) & 0xF) << 1), 13)
            take = {0: a == b, 1: a != b, 4: sa < sb, 5: sa >= sb,
                    6: a < b, 7: a >= b}[f3]
            if take:
                npc = self.pc + off
        elif op == 0x03:                                 # load
            addr = a + imm_i
            if f3 == 0: v = sx(self.load(addr, 1), 8)
            elif f3 == 1: v = sx(self.load(addr, 2), 16)
            elif f3 == 2: v = self.load(addr, 4)
            elif f3 == 4: v = self.load(addr, 1)
            elif f3 == 5: v = self.load(addr, 2)
            else: raise RuntimeError("잘못된 load")
            self.setr(rd, v)
        elif op == 0x23:                                 # store
            imm_s = sx(((ins >> 25) << 5) | ((ins >> 7) & 31), 12)
            self.store(a + imm_s, {0: 1, 1: 2, 2: 4}[f3], b)
        elif op == 0x13:                                 # op-imm
            sh = rs2
            if f3 == 0: v = a + imm_i
            elif f3 == 2: v = int(sa < imm_i)
            elif f3 == 3: v = int(a < (imm_i & MASK))
            elif f3 == 4: v = a ^ (imm_i & MASK)
            elif f3 == 6: v = a | (imm_i & MASK)
            elif f3 == 7: v = a & (imm_i & MASK)
            elif f3 == 1: v = a << sh
            elif f3 == 5: v = (sa >> sh) if f7 == 0x20 else (a >> sh)
            self.setr(rd, v)
        elif op == 0x33:                                 # op
            if f7 == 1:                                  # M 확장
                if f3 == 0: v = sa * sb
                elif f3 == 1: v = (sa * sb) >> 32
                elif f3 == 2: v = (sa * b) >> 32
                elif f3 == 3: v = (a * b) >> 32
                elif f3 == 4:
                    if b == 0: v = -1
                    elif sa == -(1 << 31) and sb == -1: v = sa
                    else:
                        q = abs(sa) // abs(sb)
                        v = q if (sa < 0) == (sb < 0) else -q
                elif f3 == 5: v = MASK if b == 0 else a // b
                elif f3 == 6:
                    if b == 0: v = sa
                    elif sa == -(1 << 31) and sb == -1: v = 0
                    else:
                        q = abs(sa) // abs(sb)
                        q = q if (sa < 0) == (sb < 0) else -q
                        v = sa - q * sb
                elif f3 == 7: v = a if b == 0 else a % b
            else:
                sh = b & 31
                if f3 == 0: v = a - b if f7 == 0x20 else a + b
                elif f3 == 1: v = a << sh
                elif f3 == 2: v = int(sa < sb)
                elif f3 == 3: v = int(a < b)
                elif f3 == 4: v = a ^ b
                elif f3 == 5: v = (sa >> sh) if f7 == 0x20 else (a >> sh)
                elif f3 == 6: v = a | b
                elif f3 == 7: v = a & b
            self.setr(rd, v)
        elif op == 0x73:                                 # system
            if ins == 0x30200073:                        # mret
                npc = self.csr.get(0x341, 0)
            elif ins in (0x00000073, 0x00100073):
                raise StopIteration("ecall/ebreak")
            elif ins == 0x10500073:                      # wfi
                pass
            else:
                c = ins >> 20
                old = self.csr.get(c, 0)
                src = rs1 if f3 >= 5 else a
                if f3 & 3 == 1: new = src
                elif f3 & 3 == 2: new = old | src
                else: new = old & ~src
                if not (f3 & 3 != 1 and rs1 == 0):
                    self.csr[c] = new & MASK
                self.setr(rd, old)
        elif op == 0x0F:                                 # fence
            pass
        else:
            raise RuntimeError(f"알 수 없는 명령 0x{ins:08x} @0x{self.pc:08x}")
        self.pc = npc & MASK
        self.steps += 1

    def run(self, max_steps=100000, until_pc=None):
        try:
            for _ in range(max_steps):
                if until_pc is not None and self.pc == until_pc:
                    return "until"
                self.step()
        except StopIteration:
            return "ecall"
        return "max"
