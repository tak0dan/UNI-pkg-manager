[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# uni

Une enveloppe unifiée autour des gestionnaires de paquets natifs et de sources supplémentaires.

## Nouveautés de la 0.8.8
- Lancer `uni` ou son alias `sunstore` sans argument ouvre directement la boutique en terminal. `uni cli`, `uni tui`, `sunstore cli` et `sunstore tui` font de même.
- Les installations et mises à jour AUR sautent le paginateur de relecture du PKGBUILD dans le flux de la Store. Les options de commande `paru` et `yay` restent disponibles lorsque UNI est lancé directement.
- Les commandes d'installation de paquets AUR, y compris les mises à jour de la Store, ont le même comportement de relecture.
- UNI compile lui-même les recettes AUR (les octets relus directement vers `makepkg`), de sorte que les hooks paru/yay de suspcheck ne les voient jamais. Lorsque `suspcheck` est installé, UNI l'exécute deux fois : le résultat de l'analyse fait partie du texte de relecture (alertes des mainteneurs d'abord), et la même barrière que celle de paru et yay s'exécute avant `makepkg` : block arrête la compilation, ask utilise le terminal (personne à qui demander dans la fenêtre de la Store, donc la compilation n'est pas faite), et une correspondance avec la liste de sanctions exige le mot de passe sudo.

```
uni install discord           # résout le bon paquet sur cette distribution
uni search swww               # un tableau pour toutes les sources activées
uni --as apt install discord  # syntaxe apt, résolue selon votre hiérarchie
uni --as flatpak install com.discordapp.Discord --dry-run
```

Lancez `uni` ou son alias `sunstore` sans argument pour ouvrir directement la boutique en terminal. Vous pouvez aussi
utiliser `uni cli`, `uni tui`, `sunstore cli` ou `sunstore tui`.

Notes de conception : [UNI_DESIGN.md](UNI_DESIGN.md).

## UNI est le moteur

Tout ce que fait une boutique d'applications vit ici, dans `uni.engine`, sans besoin de fenêtre :

| | |
|---|---|
| Catalogue et recherche | un index local instantané pour les dépôts du système ; recherche en direct dans le registre npm/pnpm et recherche de métadonnées PyPI par nom exact ; AUR, Flathub, AppImage ; sous Windows, l'index de winget (Microsoft Store recherché en direct) |
| Catégories | 12 catégories, 69 sous-catégories, issues de la spécification de menu de freedesktop.org |
| Extensions | thèmes, icônes, curseurs, fonds d'écran, widgets et plus depuis la KDE Store, décompressés en toute sécurité |
| Widgets | lister, activer et désactiver : KDE Plasma, greffons du tableau de bord Xfce, extensions GNOME, programmes de widgets Windows, Conky et Windfall |
| Profils et réglages | enregistrer, exporter et importer vos réglages, thèmes et liste d'applications |
| Planification | le moins de commandes possible pour une file ; un seul appel à l'assistant privilégié pour ce qui nécessite root |
| Programmes Windows sous Linux | toutes les versions de Wine et Proton trouvées (système, Steam, Lutris, Bottles, Heroic) et les préfixes existants |
| Détection du système | la base et les gestionnaires présents, de nouveau après chaque installation et mise à jour |
| Mises à jour de la Store | interroge l'AUR sur les bases Arch, le dernier tag de publication ailleurs |
| Ligne de commande | `uni`, `sunstore`, `uni cli ...`, `uni-cli ...` |

UNI est le moteur : une bibliothèque et une ligne de commande. [Sunshine Store](https://github.com/tak0dan/sunshine-store)
est l'interface graphique et l'interface unifiée de gestion des applications utilisée dans les Suns sélectionnables de SunshineOS. UNI fonctionne aussi de façon indépendante sur les distributions Linux prises en charge et sous Windows.

Chaque étape qui modifie le système est vérifiée ensuite par rapport au système, et son inverse est d'abord écrit
dans un script d'annulation ; le chemin est affiché à la fin. `uni sources` indique quelles sources fonctionnent ici et
pourquoi l'une ne fonctionne pas. Détails : [docs/ADAPTATION.md](docs/ADAPTATION.md).

```
uni                                    # ouvrir la boutique en terminal
sunstore                               # exactement la même commande via son alias
uni cli                                # ouvrir directement la boutique en terminal
sunstore cli                           # le même lancement direct via l'alias
uni cli install htop                   # identique à : uni install htop   (aussi : uni-cli)
uni store                              # Sunshine Store dans le terminal, lorsqu'elle est installée
uni catalog refresh | status | search krita
uni widgets                            # les widgets de ce bureau
uni widgets enable org.kde.plasma.systemmonitor.cpu
uni addons kinds | browse icons --search papirus | install icons 1166289 | remove 1166289
uni news
uni profile save Laptop | export Laptop laptop.json | import laptop.json
```

Sur Arch, le paquet installe aussi l'assistant (`/usr/lib/uni/sunstore-helper`, avec une règle polkit qui
mémorise votre approbation quelques minutes et n'accepte que des opérations simples sur les paquets) et un minuteur
facultatif d'actualisation du catalogue : `systemctl --user enable --now uni-catalog.timer`.

## Installation

**Windows 10 / 11** : une ligne dans PowerShell. Elle installe Python si nécessaire, ajoute les commandes `uni` et
`sunstore` et place **winget** en premier.

```powershell
irm https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.ps1 | iex
```

**Arch Linux** (et dérivées comme Garuda, EndeavourOS, Manjaro) : une ligne, compile et installe un paquet pacman.

```sh
git clone https://github.com/tak0dan/UNI-pkg-manager && cd UNI-pkg-manager && makepkg -si
```

**Debian, Ubuntu, Fedora, openSUSE et leurs dérivées** :

```sh
curl -fsSL https://raw.githubusercontent.com/tak0dan/UNI-pkg-manager/main/install.sh | sh
```

Elle installe UNI dans son propre environnement sous `~/.local/share/uni`, n'installe que les paquets système
manquants et ajoute le petit assistant root pour votre base. Relancez la même ligne pour mettre à jour.
Définissez `UNI_YES=1` pour une installation sans surveillance. Nécessite Python 3.11 ou plus récent.

Les sources que vous obtenez dépendent de la base du système et des gestionnaires qu'il possède réellement : le natif
(pacman avec l'AUR, apt, dnf, zypper, xbps, ou `pkg` dans Termux, qui n'offre rien d'autre), plus Flatpak et Snap lorsqu'ils sont
installés, AppImage et Wine. Le gestionnaire propre au système passe toujours en premier ; le gestionnaire d'une autre distribution qui se trouve
installé passe en dernier et ne s'exécute jamais sans sa propre confirmation (`uni update` le laisse tranquille).
Une commande `pacman` sur un système Debian (le jeu) n'est pas prise pour un gestionnaire de paquets.

Lorsqu'ils sont installés, `npm`, `pnpm` et `pip` sont des sources supplémentaires sous Windows, Linux et macOS. npm et pnpm utilisent
des préfixes dédiés par utilisateur dans le répertoire de données de UNI ; pip y crée un environnement virtuel par paquet,
si bien qu'il n'écrit jamais dans le Python du système et ne contourne pas PEP 668. npm et pnpm interrogent le registre npm. PyPI ne
fournit pas d'API de recherche générale prise en charge, donc la recherche pip se limite aux métadonnées par nom exact de projet. Sous macOS, les formules et casks
Homebrew utilisent le backend Brew existant de UNI ; les sources de paquets de langages invoquent toujours leurs CLI natives.

Vérifiez que cela fonctionne :

```sh
uni detect
```

Désinstaller : `sudo pacman -R uni-pkg-git` sur Arch. Sur les autres distributions : `rm -rf ~/.local/share/uni
~/.local/bin/uni ~/.local/bin/sunstore` et `sudo rm /usr/lib/uni/sunstore-helper
/usr/share/polkit-1/actions/io.github.tak0dan.uni.packages.policy`.

`uni` et `sunstore` sont le même programme ; utilisez le nom que vous préférez.

## Maintenance : options, mise à jour, file, migration

```
sunstore options                 # menu plein écran (style nmtui) : sources, priorité, mise à jour, file, migration
uni scan [--write]               # détecter les gestionnaires de paquets ; sous Windows --write met winget en premier
uni enable flatpak               # installer et activer une source (aussi snap, aur, nix, ...)
uni disable snap
uni update                       # mettre à jour tous les gestionnaires de paquets de la machine
uni update flatpak winget        # ou seulement certains
uni queue add install htop vlc   # rassembler des changements ...
uni queue add remove nano
uni queue run                    # ... et les exécuter avec le moins de commandes possible
uni migrate --dry-run            # Windows : montrer quels programmes un gestionnaire de paquets peut reprendre
uni migrate                      # réinstaller les correspondances exactes (demande d'abord ; rien n'est désinstallé)
uni migrate --export plan.json   # enregistrer le plan, puis sur un autre PC : uni migrate --import plan.json
```

Toute commande qui modifie le système est d'abord affichée. `--dry-run` se contente d'afficher.

**Flatpak et Snap sous Windows** sont des technologies Linux, donc uni les exécute dans WSL. Installez
d'abord WSL (`wsl --install -d Ubuntu`, puis redémarrez), puis `uni enable flatpak`. Les applications graphiques
s'ouvrent via WSLg.

**La migration** associe les programmes par nom exact dans winget. Tout ce qui est incertain (y compris les correspondances Chocolatey ou
Scoop) est listé pour que vous décidiez ;
les pilotes et environnements d'exécution ne sont jamais touchés. La réinstallation lance l'installateur du programme sur la
copie existante : fermez d'abord le programme et sauvegardez tout ce que vous ne pouvez pas perdre.

## État

Implémenté :

- Backends : pacman, AUR (via paru/yay), apt, dnf, zypper, xbps, pkg de Termux, flatpak, snap, nix, AppImage, winget,
  le Microsoft Store (la source msstore de winget ; classée après winget et avant Flatpak),
  Chocolatey, Scoop.
- Syntaxe propre à uni : `install`, `remove`, `search`, `detect`, `log`. Syntaxes étrangères : apt,
  dnf, pacman, zypper, flatpak. Les opérations unifiées sont traduites ; tout le reste passe directement.
- Résolution des noms : tables d'alias fournies et de l'utilisateur, puis Repology (en cache), puis le nom littéral.
  Chaque nom est vérifié en direct auprès de chaque source.
- Hiérarchie des sources : priorités, épinglages par terme, `--from SOURCE` ou `--<source>` (exclusif, sans repli).
- Les sources désactivées (AUR, snap par défaut) ne sont jamais choisies automatiquement, mais les correspondances sont
  affichées comme indices et dans `search`.
- Renommages et forks : `renamed` se résout automatiquement ; `fork` demande d'abord (`--accept-replacement`).
- Sécurité : refuse `pacman -Sy <pkg>` ; instantanés snapper facultatifs avant/après chaque transaction.
- Interface : questions simples pour l'installation et la suppression (choix en cas d'égalité, relecture du plan, sudo une fois, sortie en direct).
- Journaux : chaque requête native, chaque résolution et chaque transaction ; chaque transaction garde sa
  sortie complète dans un fichier.

Pas encore implémenté : sources Pacstall, COPR, OBS, PPA/extrepo ; la source de données pkgmap ;
envoi vers une flotte de machines.

## Utilisation

```
uni install <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes] [--accept-replacement]
uni remove  <name>...   [--from SOURCE | --<source>] [--dry-run] [--yes]
uni search  <term>...   [--from SOURCE | --<source>] [--json]
uni detect              [--json]
uni log                 [-n COUNT]
```

- Syntaxe : `uni -S steam` et `uni apt install steam` choisissent la syntaxe d'après le premier mot.
  `--as SYNTAX` en force une ; un lien symbolique nommé `uni-<syntax>` fait de même.
- Sources : `--flatpak`, `--aur`, `--snap`, `--pacman`, `--apt`, `--dnf`, `--zypper`, `--xbps`, `--pkg`, `--native`
  sont des raccourcis de `--from <source>`. `--from` est exclusif : rien ne se rabat sur autre chose.
- `--with <source>` (ou `--with=<source>`) équivaut à `--from` et se lit bien après une
  commande native : `uni -S steam --with flatpak` installe Steam depuis Flatpak.
- L'installation et la suppression ouvrent l'interface dans un terminal. Entrée confirme, Échap annule, `q` ferme
  lorsque l'exécution est terminée. Les commandes natives s'exécutent sans interaction après votre confirmation, sauf
  l'assistant AUR, qui s'exécute dans le terminal pour que vous puissiez relire les PKGBUILD. sudo demande le
  mot de passe une fois, avant le début de l'exécution.
- L'installation ne transmet plus `--needed`, donc une installation explicite réinstalle.
- `--yes`, les tubes (pipes) et `--dry-run` sautent l'interface et utilisent une sortie simple. Les gestionnaires natifs
  posent alors leurs propres questions.
- `--dry-run` affiche les commandes natives sans les exécuter.
- `--json` fonctionne avec `search`, `detect` et `install/remove --dry-run`.
- `-v` affiche chaque requête native sur stderr pendant son exécution.

Journaux : `~/.local/state/uni/uni.log` (résumé, un objet JSON par ligne) et
`~/.local/state/uni/transactions/<time>-<op>.log` (commandes plus sortie complète). `uni log` affiche
le résumé.

Codes de sortie : `0` succès, `1` erreur ou annulé, `2` ambigu (égalité sans interaction), `3` introuvable,
`4` refusé (fork non confirmé, commande dangereuse).

## Configuration

`~/.config/uni/config.toml` (ou `$UNI_CONFIG`, ou `--config PATH`). Les valeurs par défaut sont indiquées.

```toml
[sources]
native  = { enabled = true,  priority = 1 }
flatpak = { enabled = true,  priority = 2 }
snap    = { enabled = false, priority = 3 }
aur     = { enabled = false, priority = 4, helper = "paru" }

[pins]
discord = "flatpak"

[syntax]
mode   = "translate"           # ou "route"
route  = []                    # p. ex. ["flatpak"] : les commandes flatpak vont à flatpak seulement
notice = true                  # afficher "Understood as: ..." pour les commandes traduites

[safety]
snapper = true                 # utilisé seulement lorsque le binaire snapper existe

[resolver]
repology   = true
cache_hours = 24

[general]
sudo = "sudo"
log  = true                    # journal des transactions : ~/.local/state/uni/uni.log
```

Numéro de priorité plus petit = préféré. Une priorité égale entre candidats est une égalité : uni demande
(en interactif) ou échoue avec le code de sortie 2.

### Noms et renommages

Les correspondances de noms se trouvent dans `~/.config/uni/packages.toml` et surchargent la table fournie :

```toml
[packages.discord]
pacman  = ["discord"]
aur     = ["discord-git"]
dnf     = ["discord"]
flatpak = ["com.discordapp.Discord"]

[relations.swww]
to   = "awww"
kind = "fork"   # ou "renamed"
```

## Modes

- **Translate** (par défaut) : toute syntaxe devient une intention et passe par la hiérarchie.
  `flatpak install discord` sur Arch installe le paquet pacman et affiche l'avis.
- **Route** : une syntaxe listée dans `route = [...]` ne cherche que dans sa propre source, toujours avec le
  résolveur de uni. `uni --as flatpak install x` en mode route ne regarde que flatpak.

## Licence

GPL-3.0-or-later. Voir [LICENSE](LICENSE).

## Développement

```
python3 -m unittest discover -s tests -t . -v
```

Les tests couvrent les interfaces, le classement et les égalités du résolveur, la barrière de sécurité, les analyseurs de backends
(avec jeux de données), le cache Repology, la validation de la configuration, les requêtes pacman réelles et les
questions interactives. Les analyseurs apt, dnf, zypper et snap ne sont testés qu'avec des jeux de données : ces
gestionnaires ne sont pas installés sur la machine de développement. La CI exécute l'installateur Windows, la recherche winget,
une installation winget en file et l'analyse de migration sur un runner Windows. Flatpak et Snap
via WSL n'ont que des tests unitaires.
