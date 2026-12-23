[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# uni

Уніфікована обгортка навколо рідних менеджерів пакетів і додаткових джерел.

## Нове в 0.8.8
- Запуск `uni` або його псевдоніма `sunstore` без аргументів одразу відкриває термінальний магазин. `uni cli`, `uni tui`, `sunstore cli` і `sunstore tui` роблять те саме.
- Встановлення та оновлення AUR пропускають перегляд PKGBUILD у пейджері в потоці Store. Параметри команд `paru` і `yay` залишаються доступними під час безпосереднього запуску UNI.
- Команди встановлення пакетів AUR, зокрема оновлення Store, використовують ту саму поведінку перегляду.
- UNI сам збирає рецепти AUR (переглянуті байти напряму до `makepkg`), тож хуки paru/yay із suspcheck їх ніколи не бачать. Коли встановлено `suspcheck`, UNI запускає його двічі: результат сканування є частиною тексту перегляду (спершу сповіщення мейнтейнера), а той самий бар'єр, що й для paru та yay, виконується перед `makepkg`: block зупиняє збірку, ask використовує термінал (якщо у вікні Store нікого питати, збірку не виконують), а збіг зі списком санкцій потребує пароля sudo.

```
uni install discord           # визначає правильний пакет у цьому дистрибутиві
uni search swww               # одна таблиця за всіма ввімкненими джерелами
uni --as apt install discord  # синтаксис apt, визначений за вашою ієрархією
uni --as flatpak install com.discordapp.Discord --dry-run
```

Запустіть `uni` або його псевдонім `sunstore` без аргументів, щоб одразу відкрити термінальний магазин. Також можна
використати `uni cli`, `uni tui`, `sunstore cli` або `sunstore tui`.

Нотатки щодо дизайну: [UNI_DESIGN.md](UNI_DESIGN.md).

## UNI — це рушій

Усе, що робить магазин застосунків, міститься тут, в `uni.engine`, без потреби у вікні:

| | |
|---|---|
| Каталог і пошук | миттєвий локальний індекс для системних репозиторіїв; живий пошук у реєстрі npm/pnpm і пошук метаданих PyPI за точною назвою; AUR, Flathub, AppImage; у Windows — індекс winget (Microsoft Store шукається наживо) |
| Категорії | 12 категорій, 69 підкатегорій зі специфікації меню freedesktop.org |
| Додатки | теми, значки, курсори, шпалери, віджети та інше з KDE Store, безпечно розпаковані |
| Віджети | перелік, вмикання й вимикання: KDE Plasma, плагіни панелі Xfce, розширення GNOME, програми віджетів Windows, Conky і Windfall |
| Профілі та налаштування | збереження, експорт та імпорт ваших налаштувань, тем і списку застосунків |
| Планування | найменше команд для черги; один виклик привілейованого помічника для того, що потребує root |
| Програми Windows у Linux | усі знайдені збірки Wine і Proton (системні, Steam, Lutris, Bottles, Heroic) та наявні префікси |
| Виявлення системи | база та наявні менеджери, знову після кожного встановлення й оновлення |
| Оновлення Store | питає AUR на основах Arch, в інших випадках — найновіший тег релізу |
| Командний рядок | `uni`, `sunstore`, `uni cli ...`, `uni-cli ...` |

UNI — це рушій: бібліотека й командний рядок. [Sunshine Store](https://github.com/tak0dan/sunshine-store)
— графічний інтерфейс і уніфікований інтерфейс керування застосунками, що використовується в обираних Sun системи SunshineOS. UNI також працює самостійно на підтримуваних дистрибутивах Linux і в Windows.

Кожен крок, що змінює систему, після виконання перевіряється відносно системи, а його обернений крок спершу записується
до скрипта скасування; шлях виводиться наприкінці. `uni sources` повідомляє, які джерела тут працюють і
чому якесь не працює. Подробиці: [docs/ADAPTATION.md](docs/ADAPTATION.md).

```
uni                                    # відкрити термінальний магазин
sunstore                               # та сама команда через псевдонім
uni cli                                # відкрити термінальний магазин безпосередньо
sunstore cli                           # той самий безпосередній запуск через псевдонім
uni cli install htop                   # те саме, що: uni install htop   (також: uni-cli)
uni store                              # Sunshine Store у терміналі, коли його встановлено
uni catalog refresh | status | search krita
uni widgets                            # віджети цього робочого столу
uni widgets enable org.kde.plasma.systemmonitor.cpu
uni addons kinds | browse icons --search papirus | install icons 1166289 | remove 1166289
uni news
uni profile save Laptop | export Laptop laptop.json | import laptop.json
```

В Arch пакет також встановлює помічника (`/usr/lib/uni/sunstore-helper`, з правилом polkit, яке
запам'ятовує ваше схвалення на кілька хвилин і приймає лише прості операції з пакетами) і необов'язковий
таймер оновлення каталогу: `systemctl --user enable --now uni-catalog.timer`.

## Встановлення

**Windows 10 / 11**: один рядок у PowerShell. Він встановлює Python за потреби, додає команди `uni` і
`sunstore` і ставить **winget** на перше місце.

```powershell
irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
```

**Arch Linux** (і похідні, як-от Garuda, EndeavourOS, Manjaro): один рядок, збирає й встановлює пакет pacman.

```sh
git clone https://github.com/tak0dan/UNI-pkg-manager && cd UNI-pkg-manager && makepkg -si
```

**Debian, Ubuntu, Fedora, openSUSE та їхні похідні**:

```sh
curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
```

Він встановлює UNI у власне середовище в `~/.local/share/uni`, встановлює лише відсутні системні пакети
і додає невеликого кореневого помічника для вашої бази. Запустіть той самий рядок ще раз, щоб оновити.
Задайте `UNI_YES=1` для встановлення без нагляду. Потрібен Python 3.11 або новіший.

Які джерела ви отримаєте, залежить від бази системи та від менеджерів, які в ній справді є: рідний
(pacman з AUR, apt, dnf, zypper, xbps або `pkg` у Termux, який не пропонує нічого іншого), а також Flatpak і Snap, коли
встановлені, AppImage і Wine. Власний менеджер системи завжди перший; менеджер іншого дистрибутива, що випадково
встановлений, іде останнім і ніколи не запускається без власного підтвердження (`uni update` його не чіпає).
Команда `pacman` у системі Debian (гра) не сприймається як менеджер пакетів.

Коли встановлені, `npm`, `pnpm` і `pip` — додаткові джерела у Windows, Linux і macOS. npm і pnpm використовують
окремі префікси для користувача в каталозі даних UNI; pip створює там одне віртуальне середовище на пакет,
тож ніколи не пише до системного Python і не обходить PEP 668. npm і pnpm шукають у реєстрі npm. PyPI не
надає підтримуваного загального API пошуку, тож пошук pip — лише метадані за точною назвою проєкту. У macOS формули й casks
Homebrew використовують наявний бекенд Brew у UNI; джерела пакетів мов усе ще викликають свої рідні CLI.

Перевірте, що працює:

```sh
uni detect
```

Видалення: `sudo pacman -R uni-pkg-git` в Arch. В інших дистрибутивах: `rm -rf ~/.local/share/uni
~/.local/bin/uni ~/.local/bin/sunstore` і `sudo rm /usr/lib/uni/sunstore-helper
/usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy`.

`uni` і `sunstore` — та сама програма; використовуйте будь-яку назву.

## Обслуговування: параметри, оновлення, черга, міграція

```
sunstore options                 # повноекранне меню (у стилі nmtui): джерела, пріоритет, оновлення, черга, міграція
uni scan [--write]               # виявити менеджери пакетів; у Windows --write ставить winget першим
uni enable flatpak               # встановити та ввімкнути джерело (також snap, aur, nix, ...)
uni disable snap
uni update                       # оновити кожен менеджер пакетів на машині
uni update flatpak winget        # або лише деякі
uni queue add install htop vlc   # зібрати зміни ...
uni queue add remove nano
uni queue run                    # ... і виконати їх якомога меншою кількістю команд
uni migrate --dry-run            # Windows: показати, які програми може перейняти менеджер пакетів
uni migrate                      # перевстановити точні збіги (спершу питає; нічого не видаляється)
uni migrate --export plan.json   # зберегти план, потім на іншому ПК: uni migrate --import plan.json
```

Кожна команда, що змінює систему, спершу показується. `--dry-run` лише виводить.

**Flatpak і Snap у Windows** — технології Linux, тож uni запускає їх усередині WSL. Спершу встановіть
WSL (`wsl --install -d Ubuntu`, потім перезапустіть), а далі `uni enable flatpak`. Графічні застосунки
відкриваються через WSLg.

**Міграція** зіставляє програми за точною назвою winget. Усе непевне (зокрема збіги Chocolatey чи
Scoop) перелічується, щоб ви вирішили самі;
драйвери та середовища виконання ніколи не чіпаються. Перевстановлення запускає інсталятор програми поверх
наявної копії: спершу закрийте програму та зробіть резервну копію всього, що не можете втратити.

## Стан

Реалізовано:

- Бекенди: pacman, AUR (через paru/yay), apt, dnf, zypper, xbps, Termux pkg, flatpak, snap, nix, AppImage, winget,
  Microsoft Store (джерело msstore у winget; після winget і перед Flatpak),
  Chocolatey, Scoop.
- Власний синтаксис uni: `install`, `remove`, `search`, `detect`, `log`. Чужі синтаксиси: apt,
  dnf, pacman, zypper, flatpak. Уніфіковані операції перекладаються; усе інше передається наскрізь.
- Визначення назв: вбудовані та користувацькі таблиці псевдонімів, потім Repology (кешується), потім буквальна назва.
  Кожну назву перевіряють наживо в кожному джерелі.
- Ієрархія джерел: пріоритети, закріплення за термінами, `--from SOURCE` або `--<source>` (ексклюзивно, без запасного варіанта).
- Вимкнені джерела (AUR, snap типово) ніколи не вибираються автоматично, але збіги
  показуються як підказки та в `search`.
- Перейменування й форки: `renamed` визначається автоматично; `fork` спершу питає (`--accept-replacement`).
- Безпека: відхиляє `pacman -Sy <pkg>`; необов'язкові знімки snapper до/після кожної транзакції.
- Інтерфейс: прості питання для встановлення й видалення (вибір при рівності, перегляд плану, sudo один раз, вивід наживо).
- Журнали: кожен рідний запит, кожне визначення та кожна транзакція; кожна транзакція зберігає
  повний вивід у файлі.

Ще не реалізовано: джерела Pacstall, COPR, OBS, PPA/extrepo; джерело даних pkgmap;
розсилання на флот машин.

## Використання

```
uni install <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes] [--accept-replacement]
uni remove  <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes]
uni search  <term>...   [--from SOURCE | --<source>] [--json]
uni detect              [--json]
uni log                 [-n COUNT]
```

- Синтаксис: `uni -S steam` і `uni apt install steam` обирають синтаксис за першим словом.
  `--as SYNTAX` примушує один; символьне посилання з назвою `uni-<syntax>` робить те саме.
- Джерела: `--flatpak`, `--aur`, `--snap`, `--pacman`, `--apt`, `--dnf`, `--zypper`, `--xbps`, `--pkg`, `--native`
  — скорочення для `--from <source>`. `--from` ексклюзивний: нічого не відкочується до запасного варіанта.
- `--with <source>` (або `--with=<source>`) — те саме, що `--from`, і добре читається після
  рідної команди: `uni -S steam --with flatpak` встановлює Steam із Flatpak.
- Встановлення й видалення відкривають інтерфейс у терміналі. Enter підтверджує, Esc скасовує, `q` закриває,
  коли виконання завершилося. Рідні команди після вашого підтвердження виконуються без взаємодії, окрім
  помічника AUR, який працює в терміналі, щоб ви могли переглянути PKGBUILD. sudo питає
  пароль один раз, перед початком виконання.
- Встановлення більше не передає `--needed`, тож явне встановлення перевстановлює.
- `--yes`, канали (pipes) і `--dry-run` пропускають інтерфейс і використовують простий вивід. Рідні менеджери
  тоді ставлять власні запитання.
- `--dry-run` виводить рідні команди без їх виконання.
- `--json` працює з `search`, `detect` і `install/remove --dry-run`.
- `-v` виводить кожен рідний запит у stderr під час виконання.

Журнали: `~/.local/state/uni/uni.log` (підсумок, один об'єкт JSON на рядок) і
`~/.local/state/uni/transactions/<time>-<op>.log` (команди плюс повний вивід). `uni log` виводить
підсумок.

Коди завершення: `0` успіх, `1` помилка або скасовано, `2` неоднозначність (рівність без взаємодії), `3` не знайдено,
`4` відхилено (fork не підтверджено, небезпечна команда).

## Конфігурація

`~/.config/uni/config.toml` (або `$UNI_CONFIG`, або `--config PATH`). Показано типові значення.

```toml
[sources]
native  = { enabled = true,  priority = 1 }
flatpak = { enabled = true,  priority = 2 }
snap    = { enabled = false, priority = 3 }
aur     = { enabled = false, priority = 4, helper = "paru" }

[pins]
discord = "flatpak"

[syntax]
mode   = "translate"           # або "route"
route  = []                    # напр. ["flatpak"]: команди flatpak йдуть лише до flatpak
notice = true                  # показувати "Understood as: ..." для перекладених команд

[safety]
snapper = true                 # використовується лише коли існує бінарний файл snapper

[resolver]
repology   = true
cache_hours = 24

[general]
sudo = "sudo"
log  = true                    # журнал транзакцій: ~/.local/state/uni/uni.log
```

Менший номер пріоритету = бажаніший. Однаковий пріоритет серед кандидатів — рівність: uni питає
(інтерактивно) або завершується з кодом 2.

### Назви та перейменування

Відображення назв містяться в `~/.config/uni/packages.toml` і перевизначають вбудовану таблицю:

```toml
[packages.discord]
pacman  = ["discord"]
aur     = ["discord-git"]
dnf     = ["discord"]
flatpak = ["com.discordapp.Discord"]

[relations.swww]
to   = "awww"
kind = "fork"   # або "renamed"
```

## Режими

- **Translate** (типово): будь-який синтаксис стає наміром і проходить через ієрархію.
  `flatpak install discord` в Arch встановлює пакет pacman і виводить сповіщення.
- **Route**: синтаксис із `route = [...]` шукає лише у власному джерелі, але все ще з визначенням назв uni.
  `uni --as flatpak install x` у режимі route дивиться лише на flatpak.

## Ліцензія

GPL-3.0-or-later. Див. [LICENSE](LICENSE).

## Розробка

```
python3 -m unittest discover -s tests -t . -v
```

Тести охоплюють інтерфейси, ранжування та рівність у визначенні назв, захисний бар'єр, парсери бекендів
(з фікстурами), кеш Repology, перевірку конфігурації, живі запити pacman та
інтерактивні питання. Парсери apt, dnf, zypper і snap перевірено лише на фікстурах: ці
менеджери не встановлено на машині розробки. CI запускає інсталятор Windows, пошук winget,
встановлення winget із черги та сканування міграції на runner Windows. Flatpak і Snap
через WSL мають лише модульні тести.
