# CPUlator 에서 실행하기

CPUlator 의 File 메뉴는 **Load ELF Executable** 만 있고 raw `.bin` 을 읽지 못합니다.
그래서 `--elf` 로 `.bin` 과 똑같은 바이트를 담은 ELF 를 함께 만들어 로드합니다.

## 1. 어셈블

```bash
python3 rv32asm.py examples/asm_example1.s --elf
# → asm_example1.bin, asm_example1.lst, asm_example1.elf
```

## 2. 로드와 실행

1. https://cpulator.01xz.net/?sys=rv32-de10-lite 를 엽니다 (반드시 RISC-V DE10-Lite).
2. **File → Load ELF Executable** 에서 `prog.elf` 를 고릅니다.
   Messages 창에 `Code and data loaded from ELF executable into memory. Total size is N bytes.` 가 뜹니다.
   (N = `_bss_end − 0x10000`. `.bss` 크기까지 포함하고 그 부분은 0으로 채워집니다.)
3. Disassembly 창에서 `0x00010000` 에 `_start:` 가 보이고 PC 가 그곳에 있는지 확인합니다.
4. **Continue (F3)** 로 실행합니다.

인터럽트를 쓰는 예제(스톱워치 등)에서 "Interrupt clobbered …" 같은 경고로 멈추면
Settings → Debugging Checks 에서 해당 항목을 끄고 다시 실행합니다.

## 3. 리스팅과 비교하기

`prog.lst` 의 `ADDR CODE` 열과 CPUlator Disassembly 창의 주소 · 기계어가 한 줄씩 같아야 합니다.

- CPUlator 는 `lui + addi` 짝을 `li`, `auipc + addi` 짝을 `la` 로 다시 묶어서 보여 줍니다.
- 명세 규칙대로 `lo == 0` 이어도 `addi rd, rd, 0` 을 넣기 때문에, 같은 소스를 CPUlator 의 Editor 에서 직접
  Compile 하면(GNU as) 그 `addi` 한 줄이 없어 그 뒤 주소가 4씩 밀릴 수 있습니다. 이것은 오류가 아닙니다.

## 4. 실제로 확인한 것 (2026-11-29)

`examples/pdf_switch_led.elf` 를 CPUlator 에 로드해 실행했습니다.

| 확인 | 결과 |
|---|---|
| 로드 메시지 | `Code and data loaded from ELF executable into memory. Total size is 80 bytes.` |
| Disassembly | `_start`, `main`, `show`, `count` 심볼이 보이고 기계어가 `.lst` 와 같음 |
| SW9·SW7·SW2·SW0 을 켜고 실행 | `a0 = 0x00000285` (스위치 값을 읽어 LEDR 에 씀) |
| 카운터 | `t0 = 0x01FCAC0B` (count 가 계속 증가) |
| 레지스터 | `sp = 0x00040000`, `s0 = 0xFF200040`, `s1 = 0xFF200000`, `s2 = 0x00010040` |
