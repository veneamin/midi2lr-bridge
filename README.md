# craft-midi-bridge

MIDI-контроллер (Behringer BCR2000 и любой другой) → приложения пакета **Craft**
(LightCraft, PhotoCraft, VectorCraft, FilmCraft — «открытые аналоги» Adobe от storytold).

Мост говорит с приложением по его штатному **control channel**: JSON-строки на
`127.0.0.1:<порт>`, ровно те команды, что описаны в `docs/control-protocol.md` каждого репозитория.

## Быстрый старт (Windows)

На новой машине (например, ноутбук с другим контроллером) достаточно двух шагов — `setup.cmd`
сам поднимет venv и покажет найденные MIDI-порты; `learn.py` проверит, что сообщения реально
приходят, и напечатает номера CC/нот:

```powershell
.\setup.cmd
.\.venv\Scripts\python.exe learn.py --seconds 60
```


```powershell
py -m venv .venv
.venv\Scripts\pip install mido python-rtmidi    # необязательно, см. ниже
.\check.cmd                 # что видит мост: файлы настроек, порт, авторизация
.\run.cmd                   # запустить мост (дальше — крутилки на BCR2000)
```

`python-rtmidi` не обязателен: под Python 3.14 у него нет колеса, а сборка требует MSVC. Если пакет
не ставится, мост сам переключается на встроенный бэкенд `winmm_midi.py` — чистый `ctypes` поверх
`winmm.dll`, ставить и компилировать нечего. `run.cmd --list-midi` покажет порты в обоих случаях.

`run.cmd bcr2000.toml --debug` печатает каждое MIDI-сообщение — так ищутся реальные номера CC
и нот у пресета контроллера.

## Зачем, если в приложениях «есть MIDI»

На 2026-12-06 нативной поддержки MIDI в релизах нет:

* в `main` у LightCraft нет ни кода MIDI, ни `docs/midi.md`;
* открыт PR [storytold/lightcraft#2143](https://github.com/storytold/lightcraft/pull/2143) —
  `midi.toml` с привязками CC/нот к слайдерам Develop, Windows/macOS, без LED-фидбэка и без Linux;
* в PhotoCraft — только запрос [ #13566 ](https://github.com/storytold/photocraft/issues/13566);
* `docs/hardware-parity.md` LightCraft: «no MIDI mapping».

Сам MIDI2LR переиспользовать нельзя: он работает через плагинный SDK Lightroom и его сокет,
а не через канал Craft-приложений. Зато у Craft-приложений есть канал, написанный как раз
для внешних контроллеров — раздел «External controllers» в `docs/control-protocol.md`
LightCraft (`develop.controls`, `develop.set`, `develop.adjust`, `develop.beginInteraction`).

## Что делает мост

| MIDI | Запрос к приложению |
|---|---|
| CC в режиме **AbS** (абсолютный) | `develop.set {values: {<control>: значение}}` + LED-кольцо получает позицию обратно |
| CC в режиме **REL1/REL2/REL3** | `develop.adjust {control, delta}` с декодированием `sign_magnitude` / `twos_complement` / `offset` |
| Note / CC-кнопка | любая команда приложения: `photo.rate`, `library.next`, `develop.auto`, `edit.undo`… |
| Note с `command = "app.switch"` | переключение активного приложения (и подсветка его кнопки) |
| Крутилка в приложении без `develop.controls` | `command` + `param` + `min`/`max`: CC → одно поле команды, например `ui.set {brushSize}` |

Дополнительно:

* **Soft takeover** — ручка не дёргает слайдер при смене фото: управление берётся, когда
  положение ручки дошло до текущего значения (или пересекло его);
* **один Undo на поворот** — серия изменений оборачивается в
  `develop.beginInteraction` / `develop.endInteraction` (0.4 с тишины = конец шага);
* **LED-кольца** — значения опрашиваются (`develop.controls`) и отправляются назад в контроллер,
  поэтому кольца следуют и за правками мышью в приложении;
* переподключение к приложению при его перезапуске, без падения моста.

## Несколько приложений на одном контроллере

Один процесс держит BCR2000 (Windows отдаёт MIDI-порт только одной программе) и переключается
между приложениями по кнопке — так LightCraft остаётся основным, а PhotoCraft доступен в любой момент.

```toml
[app]
active = "lightcraft"

[apps.lightcraft]
port = 7980
kind = "develop"          # отвечает develop.controls -> абсолютные значения + LED-кольца

[apps.photocraft]
port = 7878
kind = "commands"         # только команды -> ui.set / tools.setBrush, без LED-фидбэка
connection_file = "%APPDATA%/Photocraft/agent-connection.json"

# одна и та же крутилка в двух приложениях
[[bindings]]
on = "cc"
number = 1
app = "lightcraft"
control = "light.exposure"

[[bindings]]
on = "cc"
number = 1
app = "photocraft"
command = "ui.set"
param = "brushSize"
min = 1
max = 2500
feedback = false

[[bindings]]
on = "note"
number = 44
command = "app.switch"
params = { app = "photocraft" }
```

Что происходит при переключении: старая сессия закрывается, кольца и takeover сбрасываются
(значения в другом приложении другие), кнопка активного приложения загорается, остальные гаснут.
Привязки с полем `app` работают только в своём приложении, без него — в любом (так сделаны кнопки
переключения). Порт и токен PhotoCraft читаются из `agent-connection.json` при каждом подключении,
поэтому смена порта в настройках не требует правки карты.

## Установка (Windows, там же где LightCraft)

```powershell
py -m pip install mido python-rtmidi
py bridge.py --list-midi                 # проверить, что BCR2000 виден
py bridge.py bcr2000.toml --check        # проверить приложения: файлы, порт, авторизация
py bridge.py bcr2000.toml                # запустить мост
py bridge.py bcr2000.toml --debug        # + печать каждого MIDI-сообщения
```

Канал управления у LightCraft включается один раз:

```powershell
setx LIGHTCRAFT_CONTROL_PORT 7980
# затем перезапустить LightCraft
```

или запуском из cmd: `lightcraft.exe --control 7980`.

Проверка, что канал живой (PowerShell):

```powershell
$c = New-Object Net.Sockets.TcpClient('127.0.0.1', 7980)
$w = New-Object IO.StreamWriter($c.GetStream()); $w.AutoFlush = $true
$w.WriteLine('{"id":1,"method":"engine.execute","params":{"command":"library.state"}}')
(New-Object IO.StreamReader($c.GetStream())).ReadLine()
```

## Назначение контролов (страница в браузере, как в MIDI2LR)

```powershell
.\run.cmd --map          # мост + страница на http://127.0.0.1:8899
```

Крутишь ручку или жмёшь кнопку — контрол появляется строкой в таблице. В выпадающем списке —
126 слайдеров LightCraft по секциям (Light, Color, Mixer, Grading, Detail…), готовые команды
(рейтинг, next/previous, auto, undo/redo), поля PhotoCraft (размер кисти, hardness, opacity, flow,
zoom) и переключение приложений. Назначение применяется сразу — мост уже слушает этот контрол;
«Сохранить карту» переписывает `bcr2000.toml` в новом виде. Крестик справа освобождает контрол.

Чего пока нет по сравнению с MIDI2LR: профилей/банков, тонкой настройки диапазонов на параметр,
автоподхвата LED-колец для новых привязок (кольца работают для абсолютных слайдеров LightCraft).

## Разучивание контроллера (`learn.py`)

Номера CC/нот зависят от пресета, поэтому их не угадывают, а записывают:

```powershell
.\.venv\Scripts\python.exe learn.py --seconds 300
```

Крути по одному щелчку каждый энкодер, потом нажми каждую кнопку — в `learn.log` появится
последовательность «первое касание» (`CC 85 ch1 value 42`, `NOTE 36 ch1 …`). По ней карта
и собирается: привязки идут в том же порядке, в каком ты крутил.

## Контроллер на одном компьютере, приложение — на другом

Мост умеет говорить по сети (TCP, JSON-строки), так что X-Touch на ноуте может крутить LightCraft
на домашней машине через WireGuard. Драйверов и прав администратора не нужно.

На машине с приложением (MAIN):

```powershell
.\run.cmd xtouch-mini.toml --accept-midi 10.50.0.5:7000     # слушать только на WG-адресе
```

На машине с контроллером (ноутбук):

```powershell
.\run.cmd ..\midi2lr-bridge\xtouch-mini.toml --send-midi 10.50.0.5:7000
```

Обратная связь идёт по тому же соединению: кольца и подсветка кнопок на ноуте повторяют состояние
приложения на MAIN. Проверено тестом `tests/net_test.py` (CC уходит в приложение, значение из
приложения возвращается на устройство).

Оговорки: канал без аутентификации — держите его на WG-интерфейсе (`--accept-midi <wg-ip>:7000`),
а не на `0.0.0.0`; при первом запуске Windows спросит про фаервол (или
`New-NetFirewallRule -DisplayName "craft-midi 7000" -Direction Inbound -Protocol TCP -LocalPort 7000 -Action Allow`).

## Диагностика (`--check`)

`--check` не трогает MIDI и отвечает на вопрос «почему приложение не отвечает»: какие файлы есть в
папке настроек, откуда взялся порт и токен, слушает ли кто-то порт и что отвечает приложение.

```
photocraft  (commands)
  settings folder : C:\Users\Vinny\AppData\Roaming\Photocraft
  agent-connection.json : MISSING  ...\Photocraft\agent-connection.json
  agent-control.token   : MISSING  ...\Photocraft\agent-control.token
  endpoint        : 127.0.0.1:7878 (port from config; token no)
  connect         : FAILED - [WinError 10061] ...
                    the app is not serving that port: start it with --control, or turn agents on in Preferences
```

Порт и токен мост ищет сам: `agent-connection.json` (там порт и путь к токену) -> `agent-control.token`
в папке настроек приложения. Папка по умолчанию — как её резолвят сами приложения (`craft-libs`
`app_dirs`): Windows `%APPDATA%\Photocraft`, macOS `~/Library/Application Support/Photocraft`,
Linux `$XDG_CONFIG_HOME/photocraft`; portable-копия держит данные в `<папка exe>\PhotoCraftData`
(маркер `portable.txt`). Переопределяется `settings_dir` в `[apps.<имя>]`.

## Карта (`bcr2000.toml`)

Номера CC/нот зависят от пресета BCR2000 — свои смотреть через `--debug`.
Шаблон рассчитан на 24 энкодера = CC 1..24, 8 кнопок = ноты 36..43.
У BCR2000 32 пресета: удобно сделать «банки» — свет / цвет / Color Grading / Detail,
переключая пресет на самом контроллере.

Поля привязки: `on` (`cc`/`note`/`pitch`), `number`, `channel`, `control` **или** `command`
(+`params`), `mode` (`absolute`/`nudge`), `encoding`, `step`, `takeover`, `feedback`, `label`.

## Ограничения (честно)

* **Относительные энкодеры не дают LED-фидбэка**: BCR2000 в REL-режиме показывает собственный
  счётчик, а не позицию параметра. Поэтому абсолютные слайдеры лучше вести в AbS (с takeover),
  а `wb.temp` — относительным (шкала Кельвина в LightCraft нелинейная, линейный `set` её врёт).
* Windows отдаёт MIDI-порт **одной** программе: пока мост держит контроллер, Lightroom/DAW его не видят.
* **X-Touch Mini**: режим запуска запоминается. MC-режим включается/выключается одинаково — отключить
  USB, зажать кнопку `MC`, не отпуская вставить кабель, держать до индикации (в MC загорится `MC MODE`,
  в стандартном — подсветка слоёв A/B). В MC-режиме контроллер молчит, пока хост не представится как
  Mackie Control, поэтому для моста нужен стандартный режим.
* Если энкодеры присылают `NOTE` вместо `CC`, контроллер работает в MC-режиме (X-Touch Mini и подобные):
  переключите слой/режим в Standard, либо задайте в редакторе устройства absolute CC — тогда абсолютные
  слайдеры и LED-кольца заработают как с BCR2000.
* Протокол без аутентификации у LightCraft/VectorCraft (loopback); у PhotoCraft/FilmCraft нужен
  токен — положить его в `[app] token`.
* Приложение должно рисовать окно: если оно свёрнуто/на скрытом рабочем столе, запросы
  отваливаются по таймауту (особенность их канала, не моста).
* В PhotoCraft/VectorCraft нет `develop.controls`: абсолютные крутилки работают через
  `command` + `param` + `min`/`max` (размер кисти, hardness, opacity, flow, zoom), но **без LED-фидбэка
  и без takeover** — текущее значение не из чего взять. Если нужно, читается через `ui.inspect`
  (это следующий шаг, а не то, что уже сделано).

## Тест

```bash
python3 tests/mock_test.py
```

Поднимает два макета control-сервера — LightCraft (`develop`, без токена) и PhotoCraft (`commands`,
с обязательной авторизацией) — и поддельный MIDI-порт, прогоняет реальный цикл моста по двум TCP-
соединениям и проверяет: takeover, масштабирование, декодирование REL1, группировку в один Undo,
команду по ноте, LED-фидбэк, переключение приложений, авторизацию токеном, отсутствие утечки команд
между приложениями и подсветку кнопок активного приложения.

## Файлы

* `bridge.py` — сам мост (stdlib + `mido`/`python-rtmidi` только для реальных портов)
* `bcr2000.toml` — карта под LightCraft
* `tests/mock_test.py` — проверка протокола без железа
