# selftest.s — 어셈블러 기능을 골고루 쓰는 자가 검사 프로그램
# 성공하면 a0 = 0x600D, 실패하면 a0 = 0xBAD, a1 = 실패한 검사 번호. 끝에 ecall.
        .equ    MAGIC,  0x600D
        .equ    N,      5
        .equ    MASK,   (1 << 4) | (1 << 2)          # 0x14
        .equ    NEG_A,  -'a' + 10                    # -87
        .globl  _start
        .text
_start: li      sp, _stack_top
        li      a1, 0                                # 검사 번호

# 1. li 큰 값 / 음수 / .equ 수식
        addi    a1, a1, 1
        li      t0, 0x12345FFF
        lui     t1, 0x12346
        addi    t1, t1, -1
        bne     t0, t1, fail
        addi    a1, a1, 1
        li      t0, MASK
        li      t1, 20
        bne     t0, t1, fail
        addi    a1, a1, 1
        li      t0, NEG_A
        li      t1, -87
        bne     t0, t1, fail

# 4. M 확장
        addi    a1, a1, 1
        li      t0, -7
        li      t1, 3
        mul     t2, t0, t1
        li      t3, -21
        bne     t2, t3, fail
        addi    a1, a1, 1
        div     t2, t0, t1                           # -7 / 3 = -2 (0 방향)
        li      t3, -2
        bne     t2, t3, fail
        addi    a1, a1, 1
        rem     t2, t0, t1                           # -1
        li      t3, -1
        bne     t2, t3, fail
        addi    a1, a1, 1
        li      t0, 0xFFFFFFFF
        li      t1, 2
        mulhu   t2, t0, t1                           # 1
        li      t3, 1
        bne     t2, t3, fail
        addi    a1, a1, 1
        mulh    t2, t0, t1                           # -1 * 2 의 상위 = -1
        li      t3, -1
        bne     t2, t3, fail
        addi    a1, a1, 1
        divu    t2, t0, t1                           # 0x7FFFFFFF
        li      t3, 0x7FFFFFFF
        bne     t2, t3, fail
        addi    a1, a1, 1
        remu    t2, t0, t1
        li      t3, 1
        bne     t2, t3, fail

# 11. 시프트 · 비교
        addi    a1, a1, 1
        li      t0, -16
        srai    t1, t0, 2                            # -4
        li      t2, -4
        bne     t1, t2, fail
        addi    a1, a1, 1
        srli    t1, t0, 28                           # 0xF
        li      t2, 15
        bne     t1, t2, fail
        addi    a1, a1, 1
        slt     t1, t0, zero
        sltu    t2, t0, zero
        sub     t1, t1, t2                           # 1 - 0
        li      t2, 1
        bne     t1, t2, fail
        addi    a1, a1, 1
        seqz    t1, zero
        snez    t2, t0
        and     t1, t1, t2
        beqz    t1, fail

# 15. 분기 가상 명령
        addi    a1, a1, 1
        li      t0, 5
        li      t1, -3
        ble     t0, t1, fail
        bgt     t1, t0, fail
        bleu    t1, t0, fail                         # 무부호: -3 이 더 큼
        bgtu    t0, t1, fail
        bltz    t0, fail
        bgez    t1, fail
        blez    t0, fail
        bgtz    t1, fail

# 16. 바이트 · 하프 로드 (부호/0 확장)
        addi    a1, a1, 1
        la      s0, bytes
        lb      t0, 0(s0)                            # 0x80 → -128
        li      t1, -128
        bne     t0, t1, fail
        addi    a1, a1, 1
        lbu     t0, (s0)
        li      t1, 128
        bne     t0, t1, fail
        addi    a1, a1, 1
        la      s0, halves
        lh      t0, 2(s0)                            # 0xFFFE → -2
        li      t1, -2
        bne     t0, t1, fail
        addi    a1, a1, 1
        lhu     t0, 2(s0)
        li      t1, 0xFFFE
        bne     t0, t1, fail

# 20. 스토어 후 다시 읽기 (sb / sh / sw)
        addi    a1, a1, 1
        la      s0, scratch
        li      t0, 0x11223344
        sw      t0, 0(s0)
        li      t1, 0xAA
        sb      t1, 1(s0)
        li      t1, 0xBEEF
        sh      t1, 2(s0)
        lw      t2, 0(s0)
        li      t3, 0xBEEFAA44
        bne     t2, t3, fail

# 21. 문자열 길이 (.asciz 의 끝 0)
        addi    a1, a1, 1
        la      a0, msg
        call    strlen
        li      t0, 6                                # "hello\n"
        bne     a0, t0, fail

# 22. 점프 테이블 (.word 라벨) + jalr
        addi    a1, a1, 1
        la      s0, table
        lw      t0, 8(s0)                            # table[2] = case2
        jalr    ra, 0(t0)
        li      t1, 32
        bne     a0, t1, fail

# 23. 재귀 호출 + 스택 (factorial N)
        addi    a1, a1, 1
        li      a0, N
        call    fact
        li      t0, 120
        bne     a0, t0, fail

# 24. .bss 는 0, _bss_start ~ _bss_end
        addi    a1, a1, 1
        la      t0, _bss_start
        la      t1, _bss_end
        la      t2, buf
        bne     t0, t2, fail
        bgeu    t0, t1, fail
        lw      t3, 60(t2)
        bnez    t3, fail

# 25. CSR 쓰기/읽기 (mscratch)
        addi    a1, a1, 1
        li      t0, 0x5A5A
        csrw    mscratch, t0
        csrr    t1, mscratch
        bne     t0, t1, fail
        csrsi   mscratch, 1
        csrr    t1, mscratch
        li      t2, 0x5A5B
        bne     t1, t2, fail
        csrci   mscratch, 3
        csrr    t1, mscratch
        li      t2, 0x5A58
        bne     t1, t2, fail

# 26. auipc / '.' (현재 위치)
        addi    a1, a1, 1
here:   auipc   t0, 0
        la      t1, here
        bne     t0, t1, fail
        la      t2, .
        addi    t2, t2, -16                          # here+16 = la 위치
        bne     t2, t1, fail

# 27. not / neg / mv / xor / or
        addi    a1, a1, 1
        li      t0, 0x0F0F
        not     t1, t0
        neg     t2, t0
        addi    t2, t2, -1
        bne     t1, t2, fail
        mv      t3, t0
        xor     t3, t3, t0
        or      t3, t3, zero
        bnez    t3, fail

        li      a0, MAGIC
        li      a1, 0
        ecall
fail:   li      a0, 0xBAD
        ecall

# ── 함수 ─────────────────────────────────────────
strlen: mv      t0, a0
sl_loop:
        lbu     t1, 0(t0)
        beqz    t1, sl_end
        addi    t0, t0, 1
        j       sl_loop
sl_end: sub     a0, t0, a0
        ret

fact:   addi    sp, sp, -8
        sw      ra, 4(sp)
        sw      a0, 0(sp)
        li      t0, 1
        ble     a0, t0, fact_1
        addi    a0, a0, -1
        call    fact
        lw      t0, 0(sp)
        mul     a0, a0, t0
        j       fact_ret
fact_1: li      a0, 1
fact_ret:
        lw      ra, 4(sp)
        addi    sp, sp, 8
        ret

case0:  li      a0, 10
        ret
case1:  li      a0, 21
        ret
case2:  li      a0, 32
        ret

        .data
bytes:  .byte   0x80, 1, 2, 3
halves: .half   1, 0xFFFE
msg:    .asciz  "hello\n"
        .align  2
table:  .word   case0, case1, case2
scratch: .word  0
        .bss
        .align  4
buf:    .space  64
