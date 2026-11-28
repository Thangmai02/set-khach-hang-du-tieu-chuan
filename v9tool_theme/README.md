# V9tool PySide6 / Qt Widgets theme

The theme was written to visually approximate the selected V9tool light blue-violet mockup while keeping the original Python/Playwright business logic independent of the GUI.

## Files
- `v9tool.qss`: complete Qt stylesheet.
- `assets/check.svg`: white checkmark inside a blue checkbox. The stylesheet refers to `assets/check.svg`, so ensure it resolves from the application's working directory, or replace the URL with an absolute path / Qt resource URL while loading the stylesheet.

## Apply to the GUI
```python
from pathlib import Path
from PySide6.QtWidgets import QApplication

# Load the stylesheet and make its image URLs absolute so runtime working
# directory changes do not break the checkbox icon.
qss_file = Path(__file__).resolve().parent / 'v9tool_theme' / 'v9tool.qss'
qss = qss_file.read_text(encoding='utf-8')
check_svg = (qss_file.parent / 'assets' / 'check.svg').as_posix()
qss = qss.replace('url(assets/check.svg)', f'url("{check_svg}")')
QApplication.instance().setStyleSheet(qss)
```

## Use correct objectNames
```
QMainWindow content widget -> root
Sidebar QFrame -> side
Brand QLabel -> brand
Version QLabel -> version
Sidebar navigation QPushButton -> nav (setCheckable(True))
Top header QFrame -> topbar
Title/subtitle QLabel -> title / sub
Account badge QLabel -> accountBadge
Change account QPushButton -> switchAccount
Each card QFrame -> card
Section heading QLabel -> cardTitle
Pancake connected QLabel -> successBadge
Banner QLabel -> infoBanner
Source selector QPushButton -> sourceTab (setCheckable(True))
Primary action QPushButton -> primary
Secondary action QPushButton -> secondary
Accent action QPushButton -> accent
Stop QPushButton -> stop
Progress title/main count QLabel -> progressTitle / progressMain
Four KPI card QFrames -> statAll / statOk / statRun / statBad
KPI value QLabel -> stat / statOkValue / statRunValue / statBadValue
Worker labels -> workerActive / workerWaiting / workerError / workerIdle
```

## IMPORTANT: stylesheet limitations
- QSS cannot build/rearrange the reference layout. Create a left fixed-width sidebar plus a two-column main area, QVBoxLayout/QGridLayout and card frames, then style with QSS.
- QSS cannot draw a real 0-100% circular progress arc. Use a small custom QWidget with QPainter (antialiasing), or show a standard QProgressBar.
- QSS cannot guarantee rounded card shadows. Apply `QGraphicsDropShadowEffect` sparingly to the card containers (not every child), or use borders alone for a lighter UI.
- Buttons need real icon assets / `QIcon`; a QSS gradient does not add icons.
- The screenshot is design inspiration: Page names, dates, statistics and processing state should come from the existing application's actual data.
- Keep application services, Playwright browser_data, API connections, SQLite, and Excel logic as they are. Migrate the GUI behind a clean controller/bridge layer and test signals/slots.
- The `QCheckBox` icon is relative unless translated to an absolute file path or a registered Qt resource.
