"""The help window of the Wi-Fi diagnostic dashboard (used by wifi_diag_app.py)."""

from typing import Dict, List, Tuple

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Markdown, Static, TabbedContent, TabPane

START = """
# Welcome

This tool finds out **why your Wi-Fi drops or stalls**. It only looks. It never
changes a router.

## Do this first

1. Read the **Findings** tab. The worst problem is at the top.
2. Move to a line with the **arrow keys**. What it means and what to do appear
   underneath.
3. Is Wi-Fi bad somewhere? Take the computer there and press **s** while it is
   happening.

## The colors

| Label | What to do |
|---|---|
| **Critical** | Fix this first |
| **Warning** | A measured problem, or routers in each other's way |
| **Info** | Good to know. Nothing is required |

## The tabs

| Tab | Answers |
|---|---|
| **Findings** | What is wrong? |
| **Channel plan** | Is there a better channel? |
| **Radios** | How is each router doing, and who is connected? |
| **This computer** | How good is my own connection? |
| **Spot test** | Where are packets getting lost? |
"""

CHANNELS = """
# Picking better channels

A **channel** is the lane your Wi-Fi uses. Routers and gadgets nearby that use
the same lanes get in each other's way, including your neighbors'.

## Get a suggestion

1. Press **n**, then **y**. Your ASUS routers listen for nearby networks.
   *Devices on them may pause for a few seconds.*
2. Open the **Channel plan** tab.
3. Look at the **What to do** column, and move to a line to read **why**.

## "Too many transmitters"

There are only three 2.4 GHz channels that do not overlap (1, 6 and 11). If
more of your own routers and hubs than that are within strong reach of one spot,
turn 2.4 GHz off on one of them. Changing channels cannot fix it.

## What "What to do" shows

| You see | It means |
|---|---|
| **Keep 11** | Leave it on channel 11 |
| **Try channel 1** | Channel 1 is less crowded and devices are losing data |
| **Could try 1** | Less crowded, but nothing measured is wrong. Optional |
| **Can't tell** | That router gives no list of nearby networks |

## Try one

1. Open the router's own settings page in a web browser.
2. Change **one** router's channel and save.
3. Press **n** again, and later **s**, to see whether things improved.

If only one device on a router is losing data, the cause may be that device.

A suggestion means **less crowding**. It does not promise fewer dropped
packets. If nothing improves, you can change it back.

## Where the information comes from

| Router | Hears neighbors? |
|---|---|
| ASUS | Yes, when you press **n** |
| Verizon and E3200 | Yes, from their own list. Lists over 7 days old are ignored |
| Netgear | No, so it gets no suggestion |
"""

RESULTS = """
# Reading the results

## "Packets failing now"

A router sends your data in small pieces called **packets**. Some do not arrive.
The tool counts for 60 seconds. A high number alone does not mean you lose
anything, so the tool also pings every device on your ASUS routers, lightly,
for 15 seconds each.

| You see | It means |
|---|---|
| **... is losing data** | A real problem with that device |
| **... keeps switching access points** | It hops between routers, cutting its connection each time |
| **failed sends, but no data lost** | The number is high, but devices are fine |
| **failing now** | 10% or more failed and no device could be checked |
| **fine now** | It was bad on average, but is fine at the moment |
| **not enough traffic** | Under 100 packets were sent, too few to judge |

## Spot test (press s)

It pings your routers and the internet at the same time.

| Result | What to do |
|---|---|
| **No significant loss** | Try again while the problem is happening |
| **Loss on the local Wi-Fi hop** | Look at channels and interference |
| **Loss to one device** | Check that device and how it is connected |
| **Loss to some local devices** | Check what those devices share |
| **Loss upstream of the router** | Call your internet provider |
| **No replies** | Check that this computer is connected |
"""

KEYS = """
# Keys

| Key | Does |
|---|---|
| **r** | Read everything again |
| **s** | Spot test: find where packets are lost |
| **n** | Scan for nearby networks |
| **c** | Type in channels for a router the tool cannot read |
| **e** | Save a report in the current folder |
| **?** | Open this help |
| **q** | Quit |

In this help, use **left** and **right** to change page, **up** and **down** to
scroll, and **Escape** to close.
"""


def pages(glossary: Dict[str, str]) -> List[Tuple[str, str]]:
    """Returns `(title, markdown)` for every help page."""
    rows = "\n".join(f"| **{term}** | {meaning} |"
                     for term, meaning in glossary.items())
    words = f"# Column names\n\n| Column | Meaning |\n|---|---|\n{rows}\n"
    return [("Start here", START), ("Channels", CHANNELS),
            ("Results", RESULTS), ("Keys", KEYS), ("Columns", words)]


class HelpScreen(ModalScreen):
    """How to use the tool, one short page per subject."""

    BINDINGS = [
        Binding("escape,question_mark,q", "dismiss", "Close"),
        Binding("left", "turn(-1)", "Previous page", priority=True),
        Binding("right", "turn(1)", "Next page", priority=True),
    ]
    CSS = """
    HelpScreen { align: center middle; }
    #help { width: 92; max-width: 98%; height: 95%; border: round $accent; background: $surface; }
    #help-hint { height: 1; padding: 0 1; background: $accent; color: $text; text-style: bold; }
    #help Markdown { padding: 0 1; background: $surface; }
    """

    def __init__(self, glossary: Dict[str, str]):
        super().__init__()
        self.pages = pages(glossary)
        self.number = 0

    def compose(self) -> ComposeResult:
        with Vertical(id="help"):
            yield Static("Help   \u2190 \u2192 change page   \u2191 \u2193 scroll   "
                         "Esc close", id="help-hint")
            with TabbedContent():
                for number, (title, text) in enumerate(self.pages):
                    with TabPane(title, id=f"help-{number}"):
                        with VerticalScroll():
                            yield Markdown(text)

    def on_mount(self) -> None:
        self.show(0)

    def show(self, number: int) -> None:
        """Opens a page and lets the arrow keys scroll it."""
        self.number = number % len(self.pages)
        tabs = self.query_one(TabbedContent)
        tabs.active = f"help-{self.number}"
        self.query_one(f"#help-{self.number} VerticalScroll").focus()

    def action_turn(self, step: int) -> None:
        self.show(self.number + step)

    def on_tabbed_content_tab_activated(
            self, event: TabbedContent.TabActivated) -> None:
        self.number = int(event.pane.id.split("-")[1])
