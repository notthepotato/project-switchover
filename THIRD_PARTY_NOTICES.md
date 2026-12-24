# Third-party notices

The code in this repository is GPL-3.0-or-later (see [LICENSE](LICENSE)).
**No third-party code or binaries are included in the repository.** The
migration tool uses only the Python standard library. Its registry reader,
VDF parser and bookmark converter were written for this project.

`Switchover-Setup.exe` and a built Switchover stick include GRUB, shim and Unifont
from the list below, as unchanged files from Ubuntu's packages. The exact versions
and where they come from are in `build/boot-files.sh`; their source code is at the
same place in Ubuntu's archive (source packages `grub2`, `shim` and `shim-signed`). Each keeps its own
license. Whoever distributes a built stick or image must meet those licenses,
including offering the corresponding source code for GPL components.
Confirm each entry against upstream when the component is actually added.

| Component | Used for | License | Upstream |
|---|---|---|---|
| GNU GRUB 2 | boot menu (`grubx64.efi`, signed by Canonical, from Ubuntu's `grub-efi-amd64-signed` package) | GPL-3.0-or-later | https://www.gnu.org/software/grub/ |
| shim + MokManager | Secure Boot (Microsoft-signed binaries from Ubuntu's `shim-signed` package) | BSD-2-Clause | https://github.com/rhboot/shim |
| GNU Unifont | menu font (`unicode.pf2`) | GPL-2.0-or-later with font embedding exception, or OFL-1.1 (check the release used) | https://unifoundry.com/unifont/ |
| Calamares | installer framework (planned, not used yet) | GPL-3.0-or-later (some parts under other free licenses) | https://calamares.io |
| Kubuntu ISO | the Linux that boots from the library and gets installed (downloaded by the user, not shipped) | many free licenses; see `/usr/share/doc/*/copyright` | https://kubuntu.org |
| Playwright, Chrome | browser tests of the picker UI only (development, not shipped) | Apache-2.0; Chrome's own terms | https://playwright.dev |

The migration tool calls system programs that ship with the Linux it runs on
(udisks, util-linux, NetworkManager, systemd, KDE or GNOME tools). It doesn't
include them.

## Trademark note on the live system

Canonical's intellectual property policy covers redistributing modified
Ubuntu-based images. The Switchover live system must remove Ubuntu and Kubuntu
branding (logos, names in boot screens, the installer and `os-release`) unless
Canonical grants permission. Credit goes here instead.
