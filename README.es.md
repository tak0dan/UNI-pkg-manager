[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# uni

Un envoltorio unificado sobre los gestores de paquetes nativos y fuentes adicionales.

## Novedades en 0.8.8
- Ejecutar `uni` o su alias `sunstore` sin argumentos abre directamente la tienda de terminal. `uni cli`, `uni tui`, `sunstore cli` y `sunstore tui` hacen lo mismo.
- Las instalaciones y actualizaciones del AUR omiten el paginador de revisión del PKGBUILD en el flujo de la Store. Las opciones de comando `paru` y `yay` siguen disponibles al ejecutar UNI directamente.
- Los comandos de instalación de paquetes del AUR, incluidas las actualizaciones de la Store, usan el mismo comportamiento de revisión.
- UNI compila por sí mismo las recetas del AUR (los bytes revisados directamente a `makepkg`), de modo que los hooks de paru/yay de suspcheck nunca las ven. Cuando `suspcheck` está instalado, UNI lo ejecuta dos veces: el resultado del análisis forma parte del texto de revisión (primero las alertas de mantenedores), y la misma barrera que reciben paru y yay se ejecuta antes de `makepkg`: block detiene la compilación, ask usa el terminal (si no hay a quién preguntar en la ventana de la Store, la compilación no se hace) y una coincidencia en la lista de sanciones requiere la contraseña de sudo.

```
uni install discord           # resuelve el paquete correcto en esta distribución
uni search swww               # una tabla con todas las fuentes habilitadas
uni --as apt install discord  # sintaxis de apt, resuelta según tu jerarquía
uni --as flatpak install com.discordapp.Discord --dry-run
```

Ejecuta `uni` o su alias `sunstore` sin argumentos para abrir directamente la tienda de terminal. También puedes
usar `uni cli`, `uni tui`, `sunstore cli` o `sunstore tui`.

Notas de diseño: [UNI_DESIGN.md](UNI_DESIGN.md).

## UNI es el motor

Todo lo que hace una tienda de aplicaciones vive aquí, en `uni.engine`, sin necesidad de ventana:

| | |
|---|---|
| Catálogo y búsqueda | un índice local instantáneo para los repositorios del sistema; búsqueda en vivo en el registro de npm/pnpm y consulta de metadatos de PyPI por nombre exacto; AUR, Flathub, AppImage; en Windows, el índice de winget (Microsoft Store se busca en vivo) |
| Categorías | 12 categorías, 69 subcategorías, de la especificación de menús de freedesktop.org |
| Complementos | temas, iconos, cursores, fondos de pantalla, widgets y más de la KDE Store, desempaquetados de forma segura |
| Widgets | listar, activar y desactivar: KDE Plasma, plugins del panel de Xfce, extensiones de GNOME, programas de widgets de Windows, Conky y Windfall |
| Perfiles y ajustes | guardar, exportar e importar tus ajustes, temas y lista de aplicaciones |
| Planificación | los menos comandos posibles para una cola; una sola llamada al ayudante privilegiado para lo que necesita root |
| Programas de Windows en Linux | todas las compilaciones de Wine y Proton encontradas (sistema, Steam, Lutris, Bottles, Heroic) y los prefijos existentes |
| Detección del sistema | la base y los gestores presentes, de nuevo tras cada instalación y actualización |
| Actualizaciones de la Store | consulta el AUR en bases Arch, la etiqueta de publicación más reciente en el resto |
| Línea de comandos | `uni`, `sunstore`, `uni cli ...`, `uni-cli ...` |

UNI es el motor: una biblioteca y una línea de comandos. [Sunshine Store](https://github.com/tak0dan/sunshine-store)
es la interfaz gráfica y la interfaz unificada de gestión de aplicaciones que se usa en los Suns seleccionables de SunshineOS. UNI también funciona de forma independiente en las distribuciones Linux compatibles y en Windows.

Cada paso que cambia el sistema se comprueba después contra el sistema, y su inverso se escribe primero
en un script de deshacer; la ruta se imprime al final. `uni sources` dice qué fuentes funcionan aquí y
por qué una no. Detalles: [docs/ADAPTATION.md](docs/ADAPTATION.md).

```
uni                                    # abrir la tienda de terminal
sunstore                               # exactamente el mismo comando mediante su alias
uni cli                                # abrir directamente la tienda de terminal
sunstore cli                           # el mismo arranque directo mediante el alias
uni cli install htop                   # igual que: uni install htop   (también: uni-cli)
uni store                              # Sunshine Store en el terminal, cuando está instalada
uni catalog refresh | status | search krita
uni widgets                            # los widgets de este escritorio
uni widgets enable org.kde.plasma.systemmonitor.cpu
uni addons kinds | browse icons --search papirus | install icons 1166289 | remove 1166289
uni news
uni profile save Laptop | export Laptop laptop.json | import laptop.json
```

En Arch el paquete también instala el ayudante (`/usr/lib/uni/sunstore-helper`, con una regla de polkit que
recuerda tu aprobación unos minutos y solo acepta operaciones simples de paquetes) y un temporizador opcional
de actualización del catálogo: `systemctl --user enable --now uni-catalog.timer`.

## Instalación

**Windows 10 / 11**: una línea en PowerShell. Instala Python si hace falta, añade los comandos `uni` y
`sunstore` y sitúa **winget** en primer lugar.

```powershell
irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
```

**Arch Linux** (y derivadas como Garuda, EndeavourOS, Manjaro): una línea, compila e instala un paquete de pacman.

```sh
git clone https://github.com/tak0dan/UNI-pkg-manager && cd UNI-pkg-manager && makepkg -si
```

**Debian, Ubuntu, Fedora, openSUSE y sus derivadas**:

```sh
curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
```

Instala UNI en su propio entorno bajo `~/.local/share/uni`, instala solo los paquetes del sistema
que faltan y añade el pequeño ayudante de root para tu base. Ejecuta la misma línea otra vez para actualizar.
Define `UNI_YES=1` para una instalación desatendida. Requiere Python 3.11 o superior.

Las fuentes que obtienes dependen de la base del sistema y de los gestores que realmente tiene: el nativo
(pacman con el AUR, apt, dnf, zypper, xbps, o `pkg` en Termux, que no ofrece nada más), además de Flatpak y Snap cuando están
instalados, AppImage y Wine. El gestor propio del sistema va siempre primero; el gestor de otra distribución que esté
instalado va el último y nunca se ejecuta sin una confirmación propia (`uni update` lo deja en paz).
Un comando `pacman` en un sistema Debian (el juego) no se confunde con un gestor de paquetes.

Cuando están instalados, `npm`, `pnpm` y `pip` son fuentes adicionales en Windows, Linux y macOS. npm y pnpm usan
prefijos dedicados por usuario bajo el directorio de datos de UNI; pip crea allí un entorno virtual por paquete,
de modo que nunca escribe en el Python del sistema ni elude PEP 668. npm y pnpm buscan en el registro de npm. PyPI no
ofrece una API de búsqueda general compatible, así que la consulta de pip es solo de metadatos por nombre exacto de proyecto. En macOS, las fórmulas y casks
de Homebrew usan el backend de Brew existente de UNI; las fuentes de paquetes de lenguajes siguen invocando sus CLI nativas.

Comprueba que funciona:

```sh
uni detect
```

Desinstalar: `sudo pacman -R uni-pkg-git` en Arch. En otras distribuciones: `rm -rf ~/.local/share/uni
~/.local/bin/uni ~/.local/bin/sunstore` y `sudo rm /usr/lib/uni/sunstore-helper
/usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy`.

`uni` y `sunstore` son el mismo programa; usa el nombre que prefieras.

## Mantenimiento: opciones, actualización, cola, migración

```
sunstore options                 # menú a pantalla completa (estilo nmtui): fuentes, prioridad, actualización, cola, migración
uni scan [--write]               # detectar gestores de paquetes; en Windows --write pone winget primero
uni enable flatpak               # instalar y activar una fuente (también snap, aur, nix, ...)
uni disable snap
uni update                       # actualizar todos los gestores de paquetes de la máquina
uni update flatpak winget        # o solo algunos
uni queue add install htop vlc   # reunir cambios ...
uni queue add remove nano
uni queue run                    # ... y ejecutarlos con el menor número de comandos posible
uni migrate --dry-run            # Windows: mostrar qué programas puede asumir un gestor de paquetes
uni migrate                      # reinstalar las coincidencias exactas (pregunta antes; no se desinstala nada)
uni migrate --export plan.json   # guardar el plan y luego, en otro PC: uni migrate --import plan.json
```

Todo comando que cambia el sistema se muestra antes. `--dry-run` solo imprime.

**Flatpak y Snap en Windows** son tecnologías de Linux, así que uni los ejecuta dentro de WSL. Instala
WSL primero (`wsl --install -d Ubuntu`, luego reinicia) y después `uni enable flatpak`. Las aplicaciones gráficas
se abren mediante WSLg.

**La migración** empareja programas por nombre exacto de winget. Todo lo que sea dudoso (incluidas las coincidencias de Chocolatey o
Scoop) se lista para que lo decidas;
los controladores y los entornos de ejecución nunca se tocan. Reinstalar ejecuta el instalador del programa sobre la
copia existente: cierra antes el programa y haz copia de seguridad de lo que no puedas perder.

## Estado

Implementado:

- Backends: pacman, AUR (mediante paru/yay), apt, dnf, zypper, xbps, pkg de Termux, flatpak, snap, nix, AppImage, winget,
  la Microsoft Store (la fuente msstore de winget; después de winget y antes de Flatpak),
  Chocolatey, Scoop.
- Sintaxis propia de uni: `install`, `remove`, `search`, `detect`, `log`. Sintaxis ajenas: apt,
  dnf, pacman, zypper, flatpak. Las operaciones unificadas se traducen; lo demás pasa directamente.
- Resolución de nombres: tablas de alias incluidas y del usuario, luego Repology (en caché), luego el nombre literal.
  Cada nombre se verifica en vivo contra cada fuente.
- Jerarquía de fuentes: prioridades, fijaciones por término, `--from SOURCE` o `--<source>` (exclusivo, sin alternativa).
- Las fuentes desactivadas (AUR, snap por defecto) nunca se eligen automáticamente, pero las coincidencias se
  muestran como sugerencias y en `search`.
- Renombrados frente a forks: `renamed` se resuelve automáticamente; `fork` pregunta antes (`--accept-replacement`).
- Seguridad: rechaza `pacman -Sy <pkg>`; instantáneas opcionales de snapper antes/después de cada transacción.
- Interfaz: preguntas simples para instalar y eliminar (elegir en caso de empate, revisión del plan, sudo una vez, salida en vivo).
- Registros: cada consulta nativa, cada resolución y cada transacción; cada transacción guarda su
  salida completa en un archivo.

Aún no implementado: fuentes Pacstall, COPR, OBS, PPA/extrepo; la fuente de datos pkgmap;
despacho a una flota de máquinas.

## Uso

```
uni install <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes] [--accept-replacement]
uni remove  <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes]
uni search  <term>...   [--from SOURCE | --<source>] [--json]
uni detect              [--json]
uni log                 [-n COUNT]
```

- Sintaxis: `uni -S steam` y `uni apt install steam` eligen la sintaxis por la primera palabra.
  `--as SYNTAX` fuerza una; un enlace simbólico llamado `uni-<syntax>` hace lo mismo.
- Fuentes: `--flatpak`, `--aur`, `--snap`, `--pacman`, `--apt`, `--dnf`, `--zypper`, `--xbps`, `--pkg`, `--native`
  son atajos de `--from <source>`. `--from` es exclusivo: nada recurre a una alternativa.
- `--with <source>` (o `--with=<source>`) equivale a `--from` y se lee bien tras un
  comando nativo: `uni -S steam --with flatpak` instala Steam desde Flatpak.
- Instalar y eliminar abren la interfaz en un terminal. Enter confirma, Esc cancela, `q` cierra
  cuando la ejecución ha terminado. Los comandos nativos se ejecutan sin interacción tras tu confirmación, salvo
  el ayudante del AUR, que se ejecuta en el terminal para que puedas revisar los PKGBUILD. sudo pide la
  contraseña una vez, antes de empezar la ejecución.
- Instalar ya no pasa `--needed`, así que una instalación explícita reinstala.
- `--yes`, las tuberías (pipes) y `--dry-run` omiten la interfaz y usan salida simple. Los gestores nativos
  hacen entonces sus propias preguntas.
- `--dry-run` imprime los comandos nativos sin ejecutarlos.
- `--json` funciona con `search`, `detect` e `install/remove --dry-run`.
- `-v` imprime cada consulta nativa en stderr mientras se ejecuta.

Registros: `~/.local/state/uni/uni.log` (resumen, un objeto JSON por línea) y
`~/.local/state/uni/transactions/<time>-<op>.log` (comandos más la salida completa). `uni log` imprime
el resumen.

Códigos de salida: `0` correcto, `1` error o cancelado, `2` ambiguo (empate sin interacción), `3` no encontrado,
`4` rechazado (fork no confirmado, comando inseguro).

## Configuración

`~/.config/uni/config.toml` (o `$UNI_CONFIG`, o `--config PATH`). Se muestran los valores por defecto.

```toml
[sources]
native  = { enabled = true,  priority = 1 }
flatpak = { enabled = true,  priority = 2 }
snap    = { enabled = false, priority = 3 }
aur     = { enabled = false, priority = 4, helper = "paru" }

[pins]
discord = "flatpak"

[syntax]
mode   = "translate"           # o "route"
route  = []                    # p. ej. ["flatpak"]: los comandos de flatpak van solo a flatpak
notice = true                  # mostrar "Understood as: ..." para los comandos traducidos

[safety]
snapper = true                 # se usa solo cuando existe el binario de snapper

[resolver]
repology   = true
cache_hours = 24

[general]
sudo = "sudo"
log  = true                    # registro de transacciones: ~/.local/state/uni/uni.log
```

Número de prioridad menor = preferido. Una prioridad igual entre candidatos es un empate: uni pregunta
(de forma interactiva) o falla con el código de salida 2.

### Nombres y renombrados

Las asignaciones de nombres viven en `~/.config/uni/packages.toml` y anulan la tabla incluida:

```toml
[packages.discord]
pacman  = ["discord"]
aur     = ["discord-git"]
dnf     = ["discord"]
flatpak = ["com.discordapp.Discord"]

[relations.swww]
to   = "awww"
kind = "fork"   # o "renamed"
```

## Modos

- **Translate** (por defecto): cualquier sintaxis se convierte en una intención y pasa por la jerarquía.
  `flatpak install discord` en Arch instala el paquete de pacman e imprime el aviso.
- **Route**: una sintaxis en `route = [...]` solo busca en su propia fuente, aunque con el
  resolvedor de uni. `uni --as flatpak install x` en modo route solo mira flatpak.

## Licencia

GPL-3.0-or-later. Véase [LICENSE](LICENSE).

## Desarrollo

```
python3 -m unittest discover -s tests -t . -v
```

Las pruebas cubren las interfaces, la clasificación y los empates del resolvedor, la barrera de seguridad, los analizadores de backends
(con fixtures), la caché de Repology, la validación de la configuración, las consultas vivas de pacman y las
preguntas interactivas. Los analizadores de apt, dnf, zypper y snap se prueban solo con fixtures: esos
gestores no están instalados en la máquina de desarrollo. La CI ejecuta el instalador de Windows, la búsqueda de winget,
una instalación de winget en cola y el análisis de migración en un runner de Windows. Flatpak y Snap
mediante WSL solo tienen pruebas unitarias.
