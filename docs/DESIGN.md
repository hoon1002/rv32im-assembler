# 어셈블러 동작 상세

`rv32asm.py` 는 위에서 아래로 8개 덩어리로 되어 있습니다.

| # | 덩어리 | 하는 일 |
|---|---|---|
| 1 | 상수·테이블 | 레지스터 이름, CSR 이름, 명령별 opcode/funct3/funct7 표 |
| 2 | 오류 | `AsmError`(한 줄의 오류), `NotConstant`(Pass 1 에서 아직 모르는 값) |
| 3 | 줄 분해 | 주석 제거, 라벨 분리, 피연산자 분리, 문자열·이스케이프 |
| 4 | 수식 평가기 | 숫자·문자 상수·심볼과 연산자를 C 우선순위로 계산 |
| 5 | 인코딩 함수 | 포맷 6종(R/I/S/B/U/J)을 비트로 조립, 범위 검사 |
| 6 | `Assembler` | Pass 1 → 배치 → Pass 2 → 이미지·리스팅 |
| 7 | `make_elf` | `.bin` 바이트를 최소 ELF 실행 파일로 포장 |
| 8 | `main` | 명령줄 처리, 파일 쓰기, 오류 출력 |

## 1. 한 줄을 나누는 방법

한 줄의 형식은 `[라벨:]... [명령 또는 지시어 피연산자, ...] [# 주석]` 입니다.

1. **주석 제거 (`strip_comment`)**: 왼쪽부터 읽으며 `"` 나 `'` 를 만나면 따옴표 안에 있다고 표시합니다. 따옴표 밖의 `#` 부터 줄 끝까지 버립니다. 그래서 `li a0, '#'` 나 `.asciz "a#b"` 는 그대로 남습니다.
2. **라벨 분리 (`split_labels`)**: 줄 앞이 `이름:` 꼴이면 떼어 냅니다. 여러 개가 와도 됩니다 (`a: b: nop`).
3. **명령과 피연산자**: 첫 단어를 소문자로 바꿔 명령(또는 지시어)으로 보고, 나머지를 쉼표로 나눕니다. 이때 따옴표와 괄호 안의 쉼표는 무시합니다 (`li a0, ','`, `.byte (1,2)` 같은 경우).

## 2. 수식 평가기 (`Expr`)

예제가 `.equ IRQ_MASK, (1 << IRQ_TIMER) | (1 << IRQ_KEY)` 나 `addi t0, t0, -'a' + 10` 처럼 수식을 쓰므로 작은 파서를 넣었습니다.

- **토큰**: 숫자(`10`, `0x1F`, `0b101`, `017`=8진), 문자 상수(`'A'`, `'\n'`, `'\x41'`), 이름, 연산자.
- **우선순위** (C 와 같음, 높은 것부터): 단항 `- + ~ !` → `* / %` → `+ -` → `<< >>` → `&` → `^` → `|`
- **방법**: 우선순위 등반(precedence climbing). `parse(최소우선순위)` 가 왼쪽 피연산자를 읽고, 다음 연산자의 우선순위가 최소 이상이면 오른쪽을 한 단계 높은 우선순위로 재귀 파싱합니다. 그래서 `1 + 2 * 3 = 7`, `8 - 2 - 1 = 5`(왼쪽 결합)가 됩니다.
- **나눗셈**은 C 처럼 0 방향으로 자릅니다 (`-7 / 2 = -3`).
- **심볼 해석**은 `resolve(name)` 콜백에 맡깁니다. 결과로 (값, 주소인가) 를 받습니다. 수식에 라벨이나 `.` 이 하나라도 있으면 `uses_label = True` 가 되고, 분기 대상 해석에 씁니다.

## 3. Pass 1 — 주소 정하기

줄마다 다음을 합니다. 영역은 `.text` `.data` `.bss` 셋이고, 각자 위치 카운터 `loc[sec]` 를 가집니다.

| 만난 것 | 하는 일 |
|---|---|
| 라벨 | `labels[name] = (영역, loc[영역])`. 이미 있으면 "중복 정의" 오류 |
| `.text/.data/.bss` | 현재 영역을 바꿈 (여러 번 나오면 같은 영역에 이어 붙음). 첫 줄에 없으면 `.text` |
| `.equ NAME, 값` | 수식 문자열만 저장 (나중에 필요할 때 계산). 재정의는 오류 |
| `.globl` | 이름을 표시만 함 (리스팅에 `G`) |
| `.byte/.half/.word` | 개수 × 1/2/4 바이트만큼 카운터 증가. `.half/.word` 가 정렬 안 된 주소면 경고 |
| `.ascii/.asciz` | 문자열 바이트 수 (+1) 만큼 증가 |
| `.space n` | n 증가 (`.bss` 에서도 허용) |
| `.align k` | `pad = (2^k − 주소 % 2^k) % 2^k` 만큼 증가 |
| 명령 | 4바이트. 단 `li` 는 값이 −2048~2047 이면 4, 아니면 8. `la` 는 항상 8 |

**`li` 의 크기를 Pass 1 에서 정하는 방법**: 이때는 라벨 주소를 아직 모르므로, 상수만 아는 resolver 로 값을 계산해 봅니다. 계산되면(숫자, `.equ` 상수, `_stack_top`) 값으로 크기를 정하고, 라벨이 섞여 있어서 `NotConstant` 가 나면 안전하게 8바이트로 정합니다. Pass 2 는 Pass 1 이 정한 크기를 그대로 따르므로 주소가 어긋나지 않습니다.

**배치(`layout`)**: Pass 1 이 끝나면 각 영역의 크기를 알게 되고 시작 주소를 정합니다.

```
text  = 0x00010000
data  = align16(text + text크기)
bss   = align16(data + data크기)
_bss_end = align16(bss + bss크기)
```

`.align` 은 *절대 주소* 기준이어야 하므로, 시작 주소가 바뀌면 Pass 1 을 한 번 더 돌립니다 (보통 2번이면 끝납니다).

## 4. Pass 2 — 인코딩

모든 항목을 다시 돌면서 `PC = 영역 시작 + 오프셋` 으로 두고 바이트를 만듭니다. 이제 모든 라벨 주소를 알므로 전방 참조(`call show` 에서 `show` 가 뒤에 있음)도 풀립니다.

### 포맷 6종

```
R  | funct7 | rs2 | rs1 | f3 | rd       | opcode |
I  | imm[11:0]    | rs1 | f3 | rd       | opcode |
S  | imm[11:5]| rs2 | rs1 | f3 | imm[4:0] | opcode |
B  | imm[12|10:5] | rs2 | rs1 | f3 | imm[4:1|11] | opcode |
U  | imm[31:12]                | rd       | opcode |
J  | imm[20|10:1|11|19:12]     | rd       | opcode |
```

어려운 곳은 B 와 J 입니다. 오프셋을 먼저 정수로 구한 뒤, 비트를 뽑아 제자리에 놓습니다.

```python
# B: offset = label − PC (짝수, −4096 ~ 4094)
(o>>12 & 1)<<31 | (o>>5 & 0x3F)<<25 | rs2<<20 | rs1<<15 | f3<<12 | (o>>1 & 0xF)<<8 | (o>>11 & 1)<<7 | op
# J: offset ±1 MiB
(o>>20 & 1)<<31 | (o>>1 & 0x3FF)<<21 | (o>>11 & 1)<<20 | (o>>12 & 0xFF)<<12 | rd<<7 | op
```

- `slli/srli/srai` 는 I 형식이지만 imm 자리를 `funct7(7비트) + shamt(5비트)` 로 나눠 쓰므로 `enc_r` 를 재사용합니다. `srai` 는 위 7비트가 `0100000` 입니다.
- CSR 명령은 imm 자리에 CSR 번호(0~0xFFF, 부호 없음)를 넣고, `csrr*i` 는 rs1 자리에 5비트 상수를 넣습니다.
- `ecall ebreak fence mret wfi` 는 고정 값입니다.

### li / la 보정 (가장 틀리기 쉬운 곳)

`addi` 의 12비트 즉시값은 **부호가 있습니다**. 하위 12비트가 0x800 이상이면 addi 가 음수를 더하게 되므로, 미리 상위 20비트에 1을 더해 둡니다.

```python
hi = ((v + 0x800) >> 12) & 0xFFFFF
lo = sext(v & 0xFFF, 12)          # −2048 ~ 2047
# li  : lui  rd, hi ; addi rd, rd, lo
# la  : delta = 대상 − PC(auipc 명령)  → auipc rd, hi ; addi rd, rd, lo
```

예) `li t0, 0x12345FFF` → 하위 12비트 0xFFF 는 −1 이므로 `lui t0, 0x12346` + `addi t0, t0, -1`.
명세대로 `lo == 0` 이어도 `addi` 를 생략하지 않습니다 (`li sp, _stack_top` → `lui sp,0x40` + `addi sp,sp,0`).

### 가상 명령

`encode()` 가 가상 명령을 실제 명령 목록으로 바꾸고, 각각을 `real()` 로 인코딩합니다.

| 가상 | 실제 |
|---|---|
| `nop` / `mv rd,rs` | `addi x0,x0,0` / `addi rd,rs,0` |
| `not` / `neg` | `xori rd,rs,-1` / `sub rd,x0,rs` |
| `seqz` / `snez` / `sltz` / `sgtz` | `sltiu rd,rs,1` / `sltu rd,x0,rs` / `slt rd,rs,x0` / `slt rd,x0,rs` |
| `j L` / `tail L` | `jal x0, L` |
| `jal L` / `call L` | `jal ra, L` |
| `jr rs` / `jalr rs` / `ret` | `jalr x0,0(rs)` / `jalr ra,0(rs)` / `jalr x0,0(ra)` |
| `beqz` `bnez` `bltz` `bgez` | `beq/bne/blt/bge rs, x0, L` |
| `blez` / `bgtz` | `bge x0, rs, L` / `blt x0, rs, L` |
| `bgt ble bgtu bleu a, b, L` | `blt bge bltu bgeu b, a, L` (순서 바꿈) |
| `csrr rd, csr` | `csrrs rd, csr, x0` |
| `csrw/csrs/csrc csr, rs` | `csrrw/csrrs/csrrc x0, csr, rs` (rs 가 숫자면 `…i` 형식) |
| `csrwi/csrsi/csrci csr, imm` | `csrrwi/csrrsi/csrrci x0, csr, imm` |

### 데이터 지시어

값을 수식으로 계산해 리틀엔디안으로 씁니다 (`struct.pack("<I", v)`). `.word` 에 라벨을 쓰면 그 절대 주소가 들어가므로 점프 테이블을 만들 수 있습니다. 범위: `.byte` −128~255, `.half` −32768~65535, `.word` 32비트.

## 5. 출력

- **`.bin`**: `text 바이트 ‖ 0 패딩(data 시작까지) ‖ data 바이트`. 파일 오프셋 = 주소 − 0x10000. `.bss` 는 넣지 않습니다. `open(f, "wb")` 로 진짜 바이트를 씁니다.
- **`.lst`**: `주소 기계어 확장된명령 | 원본소스`. 가상 명령은 확장된 실제 명령이 줄마다 보이고, 분기·점프는 `# → 대상주소` 가 붙어 CPUlator Disassembly 창과 한 줄씩 비교하기 쉽습니다. 끝에 심볼 테이블(이름, 주소, 영역 T/D/B, `.globl` 이면 G, `.equ` 는 `=`)이 있습니다.
- **`.elf`** (`--elf`): ELF32 헤더 + PT_LOAD 1개(가상주소 0x10000, 파일크기 = `.bin` 크기, 메모리 크기 = `_bss_end − 0x10000`) + `.text` 섹션 + 심볼 테이블. 진입점은 0x10000 입니다. 담긴 바이트는 `.bin` 과 똑같습니다.

## 6. 오류 처리

줄 하나에서 `AsmError` 가 나도 멈추지 않고 기록한 뒤 다음 줄로 넘어가서, 한 번에 모든 오류를 보여 줍니다. Pass 1 에 오류가 있으면 Pass 2 는 하지 않습니다. 오류가 하나라도 있으면 `.bin` 을 쓰지 않고 종료 코드 1 을 돌려줍니다.

```
bad.s:2: 오류: 미정의 심볼 'nowhere'
      j nowhere
1개 오류 — bad.bin 를 만들지 않았음
```
