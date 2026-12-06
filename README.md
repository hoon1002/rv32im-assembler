# rv32asm — 최소 기능 RV32IM 어셈블러

RISC-V 어셈블리 소스(`.s`)를 읽어 CPUlator `rv32-de10-lite` 에서 실행할 수 있는
raw 바이너리 이미지(`.bin`)를 만드는 Two-pass 어셈블러입니다. Python 3 표준 라이브러리만 씁니다.

## 제출 정보

| 항목 | 내용 |
|---|---|
| 과제 | 최소 기능 RV32IM 어셈블러 만들기 (개인 과제) |
| 작성자 | 이지훈 (1인) |
| AI 사용 | 사용함 (Claude). 프롬프트와 과정은 [`docs/AI_USAGE.md`](docs/AI_USAGE.md) |
| 동작 동영상 | [예제 1 스톱워치](https://youtu.be/X0038NKkfek) · [예제 4 명령 해석기](https://youtu.be/IKJhXWDDnm4) |
| 검증 결과 | 예제 4개 오류 없이 어셈블 · CPUlator 실행 확인, llvm-mc 교차 검증 불일치 0, 자동 검사 32/32 통과 ([`docs/VERIFICATION.md`](docs/VERIFICATION.md)) |

### 문서 읽는 순서

1. [`docs/DESIGN.md`](docs/DESIGN.md) — 어셈블러가 한 줄을 읽어 기계어로 바꾸기까지 (동작 디테일)
2. [`docs/VERIFICATION.md`](docs/VERIFICATION.md) — 검증 방법, 결과, 과정 중 발견한 오류와 수정
3. [`docs/CPULATOR.md`](docs/CPULATOR.md) — CPUlator 에 올려 실행하는 방법
4. [`docs/AI_USAGE.md`](docs/AI_USAGE.md) — AI 초기 생성 · 검증 프롬프트

```
prog.s ──► [Pass 1: 라벨 주소] ──► [배치] ──► [Pass 2: 인코딩] ──► prog.bin  (text ‖ 패딩 ‖ data)
                                                                 prog.lst  (주소·기계어·확장 명령·소스·심볼)
                                                                 prog.elf  (선택: CPUlator 로드용 포장)
```

## 사용법

```bash
python3 rv32asm.py prog.s              # prog.bin, prog.lst
python3 rv32asm.py prog.s --elf        # + prog.elf (CPUlator: File → Load ELF Executable)
python3 rv32asm.py prog.s -o out.bin   # 출력 이름 지정
python3 rv32asm.py prog.s --no-lst     # 리스팅 생략
python3 tests/run_tests.py             # 전체 검증 (llvm-mc 가 있으면 교차 검증까지)
```

오류가 하나라도 있으면 `.bin` 을 만들지 않고, `파일:줄: 오류: 내용` 과 그 줄의 소스를 출력합니다.

## 구현 범위

| 구분 | 내용 |
|---|---|
| CPU 명령 56개 | R 18 (정수 10 + M 8), I 15 (연산 9·로드 5·jalr), S 3, B 6, U 2, J 1, `ecall` `ebreak` `fence`, CSR 6, `mret` `wfi` |
| 가상 명령 (표) | `li la mv nop not neg j jr jal(1개) call ret beqz bnez bgt ble bgtu bleu csrr csrw csrsi csrci` |
| 가상 명령 (추가) | 예제에 쓰이는 `csrs csrc csrwi bltz bgez blez bgtz seqz snez sltz sgtz tail lla zext.b`, `jalr rs`, `add rd,rs,imm` 같은 GNU 별칭 |
| 지시어 11개 | `.text .data .bss .globl/.global .equ .byte .half .word .ascii .asciz .space .align` |
| 미리 정의된 심볼 | `TEXT_START`(0x10000) `_data_start` `_bss_start` `_bss_end` `_stack_top`(0x40000) |
| 수식 | `+ - * / % << >> & \| ^ ~ !`, 괄호, 문자 상수 `'A'` `'\n'`, `.`(현재 주소) — C 와 같은 우선순위 |
| 오류 | 미정의/중복 라벨, 즉시값·분기·점프 범위, 홀수 오프셋, 잘못된 레지스터·피연산자 개수, 모르는 명령·지시어, `.bss` 에 값, `.equ` 재정의 등 |

메모리 배치: `.text` 0x00010000 → `.data` = text 끝을 16바이트로 올림 → `.bss` = data 끝을 16바이트로 올림.
`.bin` 은 data 끝에서 끝나고 `.bss` 는 담지 않습니다.

## 파일

| 경로 | 설명 |
|---|---|
| `rv32asm.py` | 어셈블러 본체 (단일 파일) |
| `examples/` | 과제 예제 `asm_example1~4.s`(스톱워치 · 반응 속도 · 공 튀기기 · 명령 해석기), PDF 예제 2개와 각각의 `.bin` `.lst` `.elf` |
| `tests/run_tests.py` | 검증 스크립트 (llvm-mc 교차 검증 + 시뮬레이터 실행 + 오류 사례) |
| `tests/rv32sim.py` | 검증용 작은 RV32IM 시뮬레이터 |
| `tests/progs/selftest.s` | 27개 검사를 스스로 수행하는 프로그램 |
| `docs/DESIGN.md` | 어셈블러 동작 상세 (파싱, Pass 1/2, 인코딩, li/la 보정) |
| `docs/VERIFICATION.md` | 검증 과정과 결과, 발견한 오류와 수정 내역 |
| `docs/CPULATOR.md` | CPUlator 에 로드해 실행하는 방법 |
| `docs/AI_USAGE.md` | AI 사용 내역과 프롬프트 |

## 명세와 다르게 정한 부분

- **`jal label` (피연산자 1개)** 는 PDF 표에 `jal a0, label` 로 적혀 있지만, 예제가 `jal 함수` 후 `ret` 으로 돌아오므로 GNU as 와 같이 **`jal ra, label`** 로 확장합니다.
- **`li` 에 라벨(주소)을 쓰면** Pass 1 에서 값을 모르므로 항상 `lui + addi` 2명령으로 만듭니다.
- **분기·점프 대상**: 라벨이나 `.` 을 쓰면 `대상 − PC`, 순수 숫자를 쓰면 그 숫자를 오프셋으로 봅니다 (`beq a0, a1, +8`).
- **`.bss` 끝(`_bss_end`)** 도 16바이트로 올립니다 ("각 영역 끝은 16바이트 경계로 올림").
- CPUlator 는 raw `.bin` 을 직접 못 읽어서(File 메뉴는 *Load ELF Executable* 뿐) `--elf` 로 같은 바이트를 담은 ELF 를 함께 만듭니다.
