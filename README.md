# esp32-nfc-audio-emulator

Software models of two chips that often sit next to an ESP32 in NFC audio players:

- **NXP PN532** NFC reader behind its **I2C** host interface;
- **TI PCM5102A** audio DAC behind its **I2S** input.

They let you test the logic of a firmware (what it sends to the reader, how it
reacts to tags, what exactly reaches the DAC) on a PC, with virtual time and
without any hardware. Pure Python 3.10+, standard library only, nothing to install.

```
python -m unittest discover -s tests          # all tests, about 3 seconds
python examples/evo_player/run_scenario.py    # tag appears -> track plays -> tag removed -> stop
```

Краткое описание на русском — [в конце файла](#по-русски).

## What is modelled

### PN532 (`nfc_audio_emu.pn532`)

| Area | Covered |
| --- | --- |
| Frames | Normal and extended information frames, preamble / start code, LEN + LCS, TFI, DCS, postamble; ACK, NACK and the syntax error frame; building and parsing with checksum validation |
| I2C link | Address 0x24, status byte in front of every read (ready / busy), status-only polling that leaves the frame in place, ACK frame before the response, IRQ pin level |
| Flow | A new command drops the running one, host ACK aborts, host NACK repeats the last response, a frame with a bad checksum gets no ACK, an unknown or malformed command gets ACK and then the error frame |
| Commands | GetFirmwareVersion, GetGeneralStatus (basic), SAMConfiguration, RFConfiguration (items 0x01 RF field, 0x02, 0x04, 0x05 MaxRetries, 0x0A–0x0D stored), InListPassiveTarget for 106 kbps ISO 14443 Type A with 4-, 7- and 10-byte UIDs and up to two targets, PowerDown with wake-up by I2C address |
| RF field | Switched on by InListPassiveTarget, switched off by RFConfiguration; the total on-time is recorded |
| Scenario | `TagField` holds tags with presence rules: `always()`, `interval(start, stop)`, `rotating(period, window)` for a tag on a turning disc |
| Records | Every I2C transaction is kept in `Pn532.transcript`; counters and events in `Pn532.stats` |

### PCM5102A (`nfc_audio_emu.pcm5102a`)

| Area | Covered |
| --- | --- |
| I2S input | BCK, LRCK, DIN sampled edge by edge; I2S (Philips) format: data latched on the rising BCK edge, MSB one BCK after the LRCK edge, left channel while LRCK is low; 16- and 32-bit slots |
| Clock checks | Measured sample rate against the list of supported rates, BCK/LRCK ratio (32 or 64 by default), equal channel halves |
| States | Standby without valid clocks, lock after a few valid frames, standby again when the clocks stop, re-lock, sample-rate change |
| XSMT | Soft mute and un-mute ramp, mute state |
| Zero data | Auto-mute after a run of zero frames on both channels |
| Results | The received words, the "output" with the mute state applied, audible ranges, a WAV writer, bit-exact comparison with a reference stream |

`I2sTransmitter` plays the role of the microcontroller's I2S peripheral. It can
drive the DAC model edge by edge (`pins=True`, exact, roughly two seconds of CPU per second of
44.1 kHz audio) or hand over whole frames (`pins=False`) for long scenarios. A test
checks that both ways give identical results.

### Host side (`nfc_audio_emu.host`)

- `Board`: virtual time, pins, serial log, key-value storage, an in-memory SD card, battery voltage.
- `AdafruitPn532`: a driver that reproduces the bus behaviour of the I2C path of
  the Adafruit PN532 Arduino library (frames, status polling, read lengths, time-out arithmetic).
- `AudioI2s`: streams a WAV file from the virtual card into the DAC model at the pace of the virtual clock.

## How firmware is run on the models

Three ways were considered:

| Way | Runs the real C++ | Needs |
| --- | --- | --- |
| Wokwi custom chips (C compiled to WASM) next to a simulated ESP32-S3 | yes | a C-to-WASM toolchain, a Wokwi account and licence for local runs |
| Building the sketch for the host with Arduino stubs | mostly | a host C++ compiler |
| **Protocol-level models in Python plus a port of the firmware logic** | **no** | **nothing** |

This repository implements the third way. The control logic of a firmware is
ported to Python on top of `Board`, and it talks to the chip models through a
driver that behaves like the library the firmware uses. That checks state
machines, command sequences, time-outs and the audio data path. It does not
check the C++ itself, the compiler, RTOS task timing, or the libraries.

`examples/evo_player/` is such a port: an NFC record player (ESP32-S3, PN532,
PCM5102A, microSD, turntable motor). `run_scenario.py` prints the serial log,
the DAC events and a summary, and exits with 0 only if the stream received by
the DAC equals the file on the card bit for bit.
`check_firmware.py` runs eight checks of the same logic (start-up, album order,
a tag on a turning platter with different periods and window widths, unknown
tag, RF field handling, sleep paths, bit-exact audio, a record on a standing
platter) and prints a verdict for
each; it takes a few minutes. `--first-version` runs the logic as it was before
the fixes those checks led to.

The C-language Wokwi chips and a host build of real sketches are possible next
steps; they are not part of this repository.

## Using the models in your own tests

```python
from nfc_audio_emu.host import AdafruitPn532, Board
from nfc_audio_emu.pn532 import Pn532, Tag, TagField, rotating

board = Board()
field = TagField().add(Tag.ntag21x("04A2B3C4D5E680"), rotating(period_s=2.4, window_s=0.6))
chip = Pn532(board.clock, field)
board.i2c.attach(chip)

nfc = AdafruitPn532(board)
nfc.begin()
nfc.set_passive_activation_retries(2)
uid = nfc.read_passive_target_id(timeout_ms=60)   # bytes or None
```

```python
from nfc_audio_emu.pcm5102a import I2sTransmitter, Pcm5102a
from nfc_audio_emu.wav import read_wav

dac = Pcm5102a()
wav = read_wav("reference.wav")
I2sTransmitter(dac, wav.sample_rate, data_bits=wav.bits).send(wav.frames, t_ns=0)
assert not dac.clock_errors
assert dac.compare(wav.frames, bits=wav.bits)
dac.write_wav("received.wav", bits=wav.bits)
```

The tests are plain `unittest`; `pytest` runs them too.

## Sources

The models were written from the public documents of the manufacturers. No text
or figures from them are reproduced here.

- NXP, *PN532/C1 Near Field Communication (NFC) controller*, product data sheet — <https://www.nxp.com/docs/en/nxp/data-sheets/PN532_C1.pdf>
- NXP, *PN532 User Manual* (UM0701-02) — <https://www.nxp.com/docs/en/user-guide/141520.pdf>
- Texas Instruments, *PCM510xA 2.1 VRMS, 112/106/100 dB Audio Stereo DAC with PLL and 32-bit, 384 kHz PCM Interface*, data sheet — <https://www.ti.com/lit/ds/symlink/pcm5102a.pdf>
- NXP, *I2S bus specification* (UM11732) — <https://www.nxp.com/docs/en/user-manual/UM11732.pdf>
- Adafruit PN532 Arduino library (bus behaviour of the reference driver) — <https://github.com/adafruit/Adafruit-PN532>

## Limitations

Read this before trusting a green test run.

- **Nothing here has been compared with real chips.** The frame format and the
  command set follow the documents; the behaviour in corner cases is the
  author's reading of them.
- **All delays are placeholders.** `Pn532Timing` (ACK delay, command time, RF
  settling, duration of one activation attempt, wake-up time) and
  `Pcm5102aConfig` (lock time, clock-halt time-out, soft-mute ramp length,
  zero-data count, rate tolerance, allowed BCK ratios, list of sample rates)
  hold values of a plausible order of magnitude. Check them against the
  documents or measure them, then set them in your tests. Results that depend on
  these numbers (for example whether a 60 ms read time-out is long enough) are
  what-if answers, not facts about the hardware.
- PN532: transaction-level I2C only (no SCL/SDA edges, no clock stretching, no
  bus errors); no SPI or HSU; no card memory (InDataExchange, MIFARE
  authentication, NTAG page reads, NDEF), no target mode, no FeliCa / Type B /
  Jewel, no RF physics (coupling, collisions between tags are not modelled:
  two tags are simply both returned). What a read returns after the end of a
  frame, or after a busy status byte, is zero padding chosen by the model.
- PN532 PowerDown: by default the model falls asleep after the host has read
  the response; `power_down_needs_read=False` selects the other reading
  (asleep by timer). Which one matches the chip is not verified.
- PCM5102A: digital side only. No analogue output, filters, noise or
  distortion; no SCK input (PLL mode is assumed), no left-justified format, no
  de-emphasis and filter pins. The soft-mute ramp is linear in the model.
- Host side: the WAV-only `AudioI2s` is not a model of any audio library; it
  assumes 16-bit samples go to the top of 32-bit slots and that the clocks stop
  when nothing is playing. Volume below maximum is a plain linear gain.
- The firmware port is a translation by hand. A bug in the C++ that the port
  does not repeat stays invisible, and the port can have bugs of its own.

## Layout

```
src/nfc_audio_emu/pn532/      frame.py  device.py  field.py
src/nfc_audio_emu/pcm5102a/   device.py  i2s.py
src/nfc_audio_emu/host/       arduino.py  adafruit_pn532.py  audio_i2s.py
src/nfc_audio_emu/            clock.py  wav.py
examples/evo_player/          player.py  rig.py  run_scenario.py
tests/
```

## License

MIT, see [LICENSE](LICENSE).

## По-русски

Программные модели считывателя **NXP PN532** (I2C) и ЦАП **TI PCM5102A** (I2S)
для проверки логики прошивок ESP32 на компьютере, без железа. Чистый Python
3.10+, только стандартная библиотека, ставить ничего не нужно.

```
python -m unittest discover -s tests          # все тесты
python examples/evo_player/run_scenario.py    # метка появилась -> играет трек -> метку убрали -> остановка
```

Что есть:

- PN532: кадры (LEN/LCS, TFI, DCS, ACK/NACK, кадр ошибки), байт готовности и
  линия IRQ, команды GetFirmwareVersion, SAMConfiguration, RFConfiguration
  (включая выключение поля и MaxRetries), InListPassiveTarget для ISO 14443A с
  UID 4, 7 и 10 байт, PowerDown и пробуждение по I2C. Сценарий задаёт, когда
  метка в поле, в том числе периодически, как на вращающейся пластинке.
- PCM5102A: приём I2S по фронтам BCK (формат Philips, слоты 16 и 32 бита),
  проверка частоты дискретизации и отношения BCK/LRCK, XSMT, ждущий режим при
  остановке тактов, запись принятого потока в WAV и сравнение с эталоном бит в бит.
- Обвязка: виртуальная плата (время, выводы, карта памяти), драйвер, который
  ведёт себя на шине как Adafruit PN532, и пример — порт логики
  NFC-проигрывателя с полным сценарием.

Чего нет и что важно знать:

- Настоящий код C++ здесь не исполняется: логика прошивки переносится на
  Python вручную. Проверяются автомат состояний, последовательности команд,
  тайм-ауты и путь звуковых данных, но не сам C++, не библиотеки и не RTOS.
- С реальными микросхемами модели не сверялись. Все задержки и пороги
  (`Pn532Timing`, `Pcm5102aConfig`) — правдоподобные заготовки; их нужно
  сверить с документацией или измерить. Выводы, зависящие от этих чисел, — это
  ответы «что будет, если», а не свойства железа.
- Нет памяти меток (чтение страниц, NDEF), SPI/HSU, аналоговой части ЦАП.

Модели сделаны по открытым документам производителей (ссылки в разделе
[Sources](#sources)), текст документов не копируется. Лицензия MIT.
