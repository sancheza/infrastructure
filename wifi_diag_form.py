"""Form for typing in an access point's channels (used by wifi_diag_app.py)."""

from typing import Any, Dict, List, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label, Select, Static

CHANNELS = {
    "2.4": list(range(1, 12)),
    "5": [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124,
          128, 132, 136, 140, 144, 149, 153, 157, 161, 165],
}
WIDTHS = {"2.4": [20, 40], "5": [20, 40, 80, 160]}
UNKNOWN_WIDTH = 0


def _id(band: str) -> str:
    return band.replace(".", "")


class ChannelForm(ModalScreen):
    """Returns `(address, radios)` on Save and None on Cancel."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]
    CSS = """
    ChannelForm { align: center middle; }
    #form { width: 76; max-width: 98%; height: auto; max-height: 100%; border: round $accent; background: $surface; padding: 0 1; }
    #fields { height: auto; max-height: 1fr; }
    #form Horizontal { height: auto; margin-top: 1; }
    #form .gap { width: 9; }
    #form .band { width: 9; text-style: bold; margin-top: 1; }
    #form .head, #form Horizontal Select { width: 1fr; margin-right: 1; }
    #form SelectCurrent { border: none; padding: 0 1; height: 1; }
    #form Button { margin-right: 2; }
    """

    def __init__(self, aps: List[Dict[str, Any]], selected: str):
        super().__init__()
        self.aps = {ap["host"]: ap for ap in aps}
        self.selected = selected

    def compose(self) -> ComposeResult:
        with Vertical(id="form"):
            with VerticalScroll(id="fields"):
                yield Label("Access point")
                yield Select([(f"{a['name']}  ({h})", h)
                              for h, a in self.aps.items()],
                             value=self.selected, allow_blank=False,
                             compact=True, id="ap")
                yield Static(id="where")
                with Horizontal():
                    yield Label("", classes="gap")
                    for title in ("Channel", "Width", "Channel mode"):
                        yield Label(f" {title}", classes="head")
                for band in CHANNELS:
                    with Horizontal():
                        yield Label(f"{band} GHz", classes="band")
                        yield Select([(str(c), c) for c in CHANNELS[band]],
                                     prompt="Not set", compact=True,
                                     id=f"channel{_id(band)}")
                        yield Select(
                            [("Don't know", UNKNOWN_WIDTH)]
                            + [(f"{w} MHz", w) for w in WIDTHS[band]],
                            prompt="Not set", compact=True,
                            id=f"width{_id(band)}")
                        yield Select([("Fixed", "fixed"), ("Auto", "auto")],
                                     prompt="Not set", compact=True,
                                     id=f"mode{_id(band)}")
                yield Static(
                    "\nIf the page says Auto, pick Auto and the channel it "
                    "shows as current. Without a width, overlap is not checked. "
                    "Leave both channels unset to remove what you saved.")
            with Horizontal():
                yield Button("Save", variant="primary", compact=True, id="save")
                yield Button("Cancel", compact=True, id="cancel")

    def on_mount(self) -> None:
        self.fill(self.selected)

    def fill(self, host: str) -> None:
        """Shows the chosen access point's current entries."""
        self.selected = host
        self.query_one("#where", Static).update(
            f"Open http://{host} in a browser, sign in, and look in its "
            "wireless settings for the channel and width.")
        current = {r["band"]: r for r in self.aps[host].get("radios", [])}
        for band in CHANNELS:
            radio: Optional[Dict[str, Any]] = current.get(band)
            channel = self.query_one(f"#channel{_id(band)}", Select)
            width = self.query_one(f"#width{_id(band)}", Select)
            mode = self.query_one(f"#mode{_id(band)}", Select)
            channel.clear()
            width.clear()
            mode.clear()
            if radio and radio["channel"] in CHANNELS[band]:
                channel.value = radio["channel"]
                if radio.get("width") in WIDTHS[band]:
                    width.value = radio["width"]
                else:
                    width.value = UNKNOWN_WIDTH
                mode.value = "auto" if radio.get("auto") else "fixed"

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "ap" and event.value != self.selected:
            self.fill(event.value)

    def radios(self) -> List[Dict[str, Any]]:
        """Reads the form; a band with no channel is left out."""
        # Radios the form has no row for (a second 5 GHz, 6 GHz) are kept.
        shown = {r["band"]: r for r in self.aps[self.selected].get("radios", [])
                 if r["band"] in CHANNELS}
        found = [
            {k: r.get(k) for k in ("band", "channel", "width", "auto")}
            for r in self.aps[self.selected].get("radios", [])
            if r is not shown.get(r["band"])]
        for band in CHANNELS:
            channel = self.query_one(f"#channel{_id(band)}", Select).value
            if not isinstance(channel, int) or channel not in CHANNELS[band]:
                continue
            width = self.query_one(f"#width{_id(band)}", Select).value
            found.append({
                "band": band, "channel": channel,
                "width": width if width in WIDTHS[band] else None,
                "auto": self.query_one(f"#mode{_id(band)}", Select).value
                == "auto",
            })
        return found

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self.dismiss((self.selected, self.radios()))
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)
