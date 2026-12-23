"""Textual interface for the Wi-Fi diagnostic tool (used by wifi_diag.py)."""

import json
import os
import pathlib
import time
from typing import Any, Dict, List, Optional

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (DataTable, Footer, Header, ProgressBar, Static,
                             TabbedContent, TabPane)

from core import wifi_channel_store
from core import wifi_client
from core import wifi_collect
import wifi_diag_form

STYLES = {"Critical": "bold white on red", "Warning": "bold black on #ffaf00",
          "Info": "bold black on cyan"}
BAND_STYLES = {"2.4": "#ffaf00", "5": "cyan", "6": "#af87ff"}

GLOSSARY = {
    "Severity": "Critical: likely causing drops now. Warning: worth fixing. Info: context.",
    "Finding": "What was detected. Highlight a row to read the detail and the fix.",
    "Access point": "The router or access point.",
    "Band": "Radio frequency band in GHz.",
    "Channel": "Primary channel number the radio is on.",
    "Width": "Channel width in MHz. Wider is faster but overlaps more neighbors.",
    "Mode": "Fixed: the channel stays put. Auto: the access point may move it.",
    "Uses": "Channels covered at this width.",
    "Power": "Transmit power setting, percent of the maximum.",
    "Suggested": "Channel @ width with the least overlap from networks the access point hears. '=' means keep it, '-' means no suggestion. Highlight the row to see why.",
    "Network": "Network name (SSID) the radio broadcasts.",
    "Stations": "Devices connected to this radio right now.",
    "Failed now": "Share of sent packets that failed in the last measurement. 10% or more is a warning. 'low traffic' means under 100 packets, too few to judge.",
    "Average": "Radios tab: failed share since the access point started, which is history. Spot test tab: average round trip in milliseconds.",
    "Device": "MAC address of a connected device.",
    "Signal": "Signal the access point hears from the device, in dBm. Closer to 0 is stronger; -65 or better is strong.",
    "To device": "Rate the access point last used to send to the device, Mbps. This is the device's receive rate.",
    "From device": "Rate the device last used to send to the access point, Mbps.",
    "Item": "Which fact about this computer.",
    "Value": "Current reading. A dash means the system did not report it.",
    "Target": "Device or address being pinged.",
    "Address": "IP address pinged.",
    "Sent": "Pings sent.",
    "Lost": "Share of pings with no reply. 2% or more counts as loss.",
    "95th": "95 of every 100 replies were at least this fast, in milliseconds.",
    "Worst": "Slowest reply in milliseconds.",
}

TABLES = {
    "findings": ["Severity", "Finding"],
    "channels": ["Access point", "Band", "Channel", "Width", "Mode", "Uses",
                 "Power", "Suggested"],
    "radios": ["Access point", "Band", "Network", "Stations", "Failed now",
               "Average"],
    "stations": ["Access point", "Band", "Device", "Signal", "To device",
                 "From device"],
    "client": ["Item", "Value"],
    "spot": ["Target", "Address", "Sent", "Lost", "Average", "95th", "Worst"],
}


def dash(value: Any, suffix: str = "") -> str:
    """Formats a value, or `-` when there is none."""
    return "-" if value is None else f"{value}{suffix}"


def table_rows(report: Dict[str, Any]) -> Dict[str, List[List[Any]]]:
    """Builds the rows of every table from a report."""
    from core import wifi_channels, wifi_findings  # only the view needs them
    suggested = {(s["ap"], s["band"], s["current"]): s
                 for s in report["suggestions"]}
    rows: Dict[str, List[List[Any]]] = {name: [] for name in TABLES}
    for f in report["findings"]:
        rows["findings"].append([
            Text(f" {f['severity']} ", style=STYLES[f["severity"]]), f["title"]])
    for ap in report["access_points"]:
        for r in ap["radios"]:
            if not r.get("up", True):
                continue
            band = Text(r["band"], style=BAND_STYLES.get(r["band"], ""))
            width = r.get("width")
            uses = "-"
            if width and r["band"] != "2.4":
                uses = ",".join(map(str, wifi_channels.occupied(
                    r["band"], r["channel"], width)))
            elif width:
                low, high = wifi_channels.span("2.4", r["channel"], width)
                uses = f"{low:.0f}-{high:.0f} MHz"
            plan = suggested.get(
                (ap["name"], r["band"], f"{r['channel']} @ {width or '?'}"))
            keep = plan and plan["suggested"] != "-"
            move = Text("=" if keep else "-", style="green" if keep else "dim")
            if plan and plan["change"]:
                move = Text(plan["suggested"], style="bold #ffaf00")
            rows["channels"].append([
                ap["name"], band, r["channel"], dash(width),
                "Auto" if r.get("auto") else "Fixed", uses,
                dash(r.get("tx_power_percent"), "%"), move])
            if ap["type"] != "asus":
                continue
            mine = [s for s in ap["stations"] if s["band"] == r["band"]]
            now = r.get("tx_now")
            percent = now["percent"] if now else None
            current = Text("-" if not now else "low traffic", style="dim")
            if percent is not None:
                style = ("red" if percent >= 25 else
                         "#ffaf00" if percent >= 10 else "green")
                current = Text(f"{percent}%", style=style)
            rows["radios"].append([
                ap["name"], band, r.get("ssid", "-"), len(mine), current,
                Text(dash(wifi_findings.average_percent(r), "%"), style="dim")])
        for s in ap["stations"]:
            signal = s["rssi_dbm"]
            style = ("green" if (signal or -99) >= -60 else
                     "#ffaf00" if (signal or -99) >= -74 else "red")
            rows["stations"].append([
                ap["name"], dash(s["band"]), s["mac"],
                Text(dash(signal, " dBm"), style=style), s["ap_tx_mbps"],
                s["ap_rx_mbps"]])
    client = report["client"]
    for label, key, unit in (
            ("Interface", "interface", ""), ("MAC address", "mac", ""),
            ("IP address", "ip", ""), ("IPv4 setup", "config_method", ""),
            ("Router", "router", ""), ("DNS server", "dns", ""),
            ("Access point", "ap_name", ""), ("BSSID", "bssid", ""),
            ("Band", "band", " GHz"), ("Channel", "channel", ""),
            ("Width", "width", " MHz"), ("Signal", "rssi_dbm", " dBm"),
            ("Noise", "noise_dbm", " dBm"), ("Send rate", "tx_mbps", " Mbps"),
            ("Receive rate", "rx_mbps", " Mbps"),
            ("Channel busy", "cca_percent", "%")):
        rows["client"].append([label, dash(client.get(key), unit)])
    if client.get("rssi_dbm") is not None and client.get("noise_dbm"):
        rows["client"].append(["Signal to noise", f"{client['rssi_dbm'] - client['noise_dbm']:.0f} dB"])
    for t in (report["spot_test"] or {}).get("targets", []):
        lost = t["loss_percent"]
        rows["spot"].append([
            t["name"], t["host"], t["sent"],
            Text(f"{lost}%", style="red" if lost >= 2 or not t["received"]
                 else "green"),
            dash(t["avg_ms"]), dash(t["p95_ms"]), dash(t["max_ms"])])
    return rows


GETTING_STARTED = [
    ("Start here", [
        ("1", "Read the Findings tab from the top. The worst problem is first."),
        ("2", "Highlight a row to see the detail and the fix below the list."),
        ("3", "Go to where the Wi-Fi is bad and press s while it is happening."),
        ("4", "Change one thing, then press s again and compare."),
        ("5", "If a finding says channels are not entered, highlight it and "
              "press c."),
    ]),
    ("Tabs", [
        ("Findings", "What is wrong and what to do."),
        ("Channel plan", "Channels in use and suggested ones; highlight a row "
                         "to see why."),
        ("Radios", "Failed packets now and on average, and every connected device."),
        ("This computer", "Your signal, speed and IP settings."),
        ("Spot test", "Which targets lost packets in the last test."),
    ]),
    ("Severity", [
        ("Critical", "Likely causing drops now. Fix first."),
        ("Warning", "Worth fixing."),
        ("Info", "Background, such as something the tool could not read."),
    ]),
    ("Spot test results", [
        ("No significant loss", "Run it again when the problem is happening."),
        ("Loss on the local Wi-Fi hop", "Fix channel overlap or interference."),
        ("Loss to one device", "Check that device and how it is connected."),
        ("Loss to some local devices", "Check what those devices share."),
        ("Loss upstream of the router", "Contact your internet provider."),
        ("No replies", "Check that this computer is connected."),
    ]),
    ("Keys", [
        ("r", "Read everything again."),
        ("s", "Run a spot test."),
        ("n", "Scan for nearby networks, for better channel suggestions."),
        ("c", "Enter or correct channels for access points the tool cannot "
              "read."),
        ("e", "Save the report as a JSON file in the current folder."),
        ("?", "Open this help. Escape closes it."),
        ("q", "Quit."),
    ]),
]


def help_text() -> Text:
    """Builds the help page: how to use the tool, then what each column means."""
    text = Text()
    sections = GETTING_STARTED + [("Columns", list(GLOSSARY.items()))]
    for heading, entries in sections:
        text.append(f"{heading}\n", style="bold reverse cyan")
        for term, meaning in entries:
            text.append(f"  {term}", style="bold #ffaf00")
            text.append(f"  {meaning}\n")
        text.append("\n")
    return text


class HelpScreen(ModalScreen):
    """How to use the tool."""

    BINDINGS = [Binding("escape,question_mark,q", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="help"):
            yield Static(help_text())

    def on_mount(self) -> None:
        self.query_one("#help").focus()


class ScanConfirm(ModalScreen):
    """Asks before a scan, because it interrupts devices briefly."""

    BINDINGS = [Binding("y", "answer(True)", "Scan"),
                Binding("n,escape", "answer(False)", "Cancel")]

    def compose(self) -> ComposeResult:
        yield Static(
            "Scan for nearby networks?\n\nThe ASUS access points leave their "
            "channel for a few seconds, so devices on them may stall. No "
            "setting is changed.\n\ny: scan    n: cancel", id="confirm")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class WifiDiagApp(App):
    """The dashboard."""

    TITLE = "Wi-Fi Diagnostics"
    CSS = """
    #progress { height: auto; border: round $accent; padding: 0 1; display: none; }
    #summary { height: auto; padding: 0 1; }
    #detail { height: 7; border-top: solid $accent; padding: 0 1; }
    #why { height: 6; border-top: solid $accent; padding: 0 1; }
    ScanConfirm { align: center middle; }
    #confirm { width: 64; max-width: 95%; border: round $warning; background: $surface; padding: 1 2; }
    HelpScreen { align: center middle; }
    #help { width: 90%; height: 90%; border: round $accent; background: $surface; padding: 1 2; }
    """
    BINDINGS = [
        Binding("r", "audit", "Refresh"),
        Binding("s", "spot", "Spot test"),
        Binding("n", "scan", "Scan neighbors"),
        Binding("c", "channels", "Enter channels"),
        Binding("e", "export", "Save JSON"),
        Binding("question_mark", "help", "Help"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, config: Dict[str, Any], routers: Optional[str],
                 duration: float, interval: float, start_spot: bool = False,
                 watch: float = wifi_collect.WATCH_SECONDS):
        super().__init__()
        self.config, self.routers = config, routers
        self.duration, self.interval = duration, interval
        self.start_spot, self.watch = start_spot, watch
        self.report: Optional[Dict[str, Any]] = None
        self.running = False
        self.steps: List[str] = []
        self.current = 0
        self.started = 0.0

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="progress"):
            yield Static(id="headline")
            yield ProgressBar(id="bar", show_eta=False)
            yield Static(id="steps")
        yield Static(id="summary")
        with TabbedContent():
            for tab, title, tables in (
                    ("t-findings", "Findings", ["findings"]),
                    ("t-channels", "Channel plan", ["channels"]),
                    ("t-radios", "Radios", ["radios", "stations"]),
                    ("t-client", "This computer", ["client"]),
                    ("t-spot", "Spot test", ["spot"])):
                with TabPane(title, id=tab):
                    for name in tables:
                        yield DataTable(id=name, cursor_type="row",
                                        zebra_stripes=True)
                    if tab == "t-findings":
                        yield Static(id="detail")
                    if tab == "t-channels":
                        yield Static(id="why")
        yield Footer()

    def on_mount(self) -> None:
        for name, columns in TABLES.items():
            self.query_one(f"#{name}", DataTable).add_columns(*columns)
        self.set_interval(0.5, self.draw_progress)
        self.begin(self.start_spot)

    def action_audit(self) -> None:
        self.begin(False)

    def action_spot(self) -> None:
        self.begin(True)

    def action_scan(self) -> None:
        if not self.running:
            self.push_screen(ScanConfirm(), self.scan_confirmed)

    def scan_confirmed(self, yes: Optional[bool]) -> None:
        if yes:
            self.begin(False, scan=True)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def manual_aps(self) -> List[Dict[str, Any]]:
        """Access points whose channels have to be typed in."""
        return [a for a in (self.report or {}).get("access_points", [])
                if a["host"] and (a["type"] == "manual"
                                  or a["type"] != "asus" and a["error"])]

    def action_channels(self) -> None:
        aps = self.manual_aps()
        if self.running or not aps:
            self.notify("Every access point found is read automatically."
                        if self.report and not self.running
                        else "Wait for the reading to finish.")
            return
        row = self.query_one("#findings", DataTable).cursor_row
        findings = self.report["findings"]
        chosen = findings[row].get("ap") if 0 <= row < len(findings) else None
        if not chosen:
            chosen = next((a["host"] for a in aps if not a["radios"]),
                          aps[0]["host"])
        self.push_screen(wifi_diag_form.ChannelForm(aps, chosen),
                         self.save_channels)

    def save_channels(self, result: Optional[tuple]) -> None:
        """Stores the form's answer and reruns the checks."""
        if result is None:
            return
        host, radios = result
        try:
            wifi_channel_store.save(host, radios)
        except OSError as error:
            self.notify(f"Not saved: {error}", severity="error")
            return
        for ap in self.manual_aps():
            if ap["host"] == host:
                ap["radios"] = wifi_collect.manual_radios(radios)
        self.show(wifi_collect.build_report(
            self.config, self.report["access_points"], self.report["client"],
            {}, self.report["spot_test"], self.report["address_findings"]), False)
        self.notify("Channels saved." if radios else "Channels removed.")

    def check_action(self, action: str, parameters: tuple) -> Optional[bool]:
        if action in ("audit", "spot", "scan", "channels") and self.running:
            return None
        return True

    def begin(self, spot: bool, scan: bool = False) -> None:
        """Starts a run unless one is already going."""
        if self.running:
            return
        self.running = True
        self.steps = wifi_collect.SPOT_STEPS if spot else wifi_collect.AUDIT_STEPS
        self.current, self.started = 0, time.monotonic()
        self.query_one("#progress").display = True
        self.query_one("#summary", Static).update(
            "Spot test running. Use the network as you normally would."
            if spot else "Reading the network and measuring failed packets.")
        self.refresh_bindings()
        self.draw_progress()
        self.collect(spot, scan)

    def on_step(self, name: str) -> None:
        self.current = self.steps.index(name)
        self.draw_progress()

    def draw_progress(self) -> None:
        if not self.running:
            return
        total = len(self.steps)
        elapsed = time.monotonic() - self.started
        headline = f"{self.steps[self.current]}: step {self.current + 1} of {total}, {100 * self.current // total}%, {elapsed:.0f}s elapsed"
        if self.steps:
            expected = (self.duration + 30 if "Ping all targets" in self.steps
                        else self.watch + 10)
            left = max(expected - elapsed, 5)
            headline += f", about {left:.0f}s left (estimate)"
        self.query_one("#headline", Static).update(headline)
        self.query_one("#bar", ProgressBar).update(
            total=total, progress=self.current)
        lines = Text()
        for number, step in enumerate(self.steps):
            state, style = (("Done", "green") if number < self.current else
                            ("Running", "bold cyan") if number == self.current
                            else ("Waiting", "dim"))
            lines.append(f"{state:<8} {step}\n", style=style)
        self.query_one("#steps", Static).update(lines)
        self.title = f"({self.current + 1}/{total}) Wi-Fi Diagnostics"

    @work(thread=True, exclusive=True)
    def collect(self, spot: bool, scan: bool) -> None:
        try:
            report = wifi_collect.run(
                self.config, self.routers, spot, self.duration, self.interval,
                lambda name: self.call_from_thread(self.on_step, name),
                watch=self.watch, scan=scan)
        except Exception as error:  # isolation point: show it, keep the app up
            self.log.error(repr(error))
            self.call_from_thread(self.failed, f"{type(error).__name__}: {error}")
            return
        self.call_from_thread(self.show, report, spot)

    def failed(self, message: str) -> None:
        self.running = False
        self.query_one("#steps", Static).update(
            Text(f"Failed   {self.steps[self.current]}", style="bold red"))
        self.title = "Failed - Wi-Fi Diagnostics"
        self.query_one("#summary", Static).update(Text(
            f"Failed at '{self.steps[self.current]}': {message}\nPress r to try again.",
            style="bold red"))
        self.refresh_bindings()

    def show(self, report: Dict[str, Any], spot: bool) -> None:
        """Fills every table from a finished report."""
        previous = (self.report or {}).get("spot_test")
        if not spot and not report["spot_test"]:
            report["spot_test"] = previous
        self.report, self.running = report, False
        self.query_one("#progress").display = False
        self.title = "Done - Wi-Fi Diagnostics"
        for name, rows in table_rows(report).items():
            table = self.query_one(f"#{name}", DataTable)
            table.clear()
            for row in rows:
                table.add_row(*row)
        summary = Text()
        for severity, style in STYLES.items():
            count = sum(f["severity"] == severity for f in report["findings"])
            summary.append(f" {count} {severity} ", style=style)
            summary.append(" ")
        test = report["spot_test"]
        summary.append(f"  Spot test: {test['verdict']}" if test else
                       "  Press s to run a spot test, ? for help.", style="bold")
        self.query_one("#summary", Static).update(summary)
        self.show_detail(0)
        self.show_why(0)
        if spot:
            self.query_one(TabbedContent).active = "t-spot"
        self.refresh_bindings()

    def show_detail(self, row: int) -> None:
        findings = (self.report or {}).get("findings", [])
        text = Text("Nothing found.")
        if 0 <= row < len(findings):
            item = findings[row]
            text = Text(item["title"] + "\n", style="bold")
            text.append(item["detail"] + "\n")
            if item["action"]:
                text.append("Fix: " + item["action"], style="green")
        self.query_one("#detail", Static).update(text)

    def show_why(self, row: int) -> None:
        """Explains the suggestion on the highlighted channel plan row."""
        plan = {(s["ap"], s["band"], s["current"]): s
                for s in (self.report or {}).get("suggestions", [])}
        table = self.query_one("#channels", DataTable)
        text = Text("No suggestion for this radio.")
        if 0 <= row < table.row_count:
            cells = table.get_row_at(row)
            ap, band, channel, width = (str(c) for c in cells[:4])
            item = plan.get((ap, band, f"{channel} @ {width}"))
            if item:
                text = Text(f"{ap} {band} GHz: {item['data']}\n", style="bold")
                text.append(item["reason"])
        self.query_one("#why", Static).update(text)

    def on_data_table_row_highlighted(
            self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id == "findings":
            self.show_detail(event.cursor_row)
        elif event.data_table.id == "channels":
            self.show_why(event.cursor_row)

    def action_export(self) -> None:
        if not self.report:
            self.notify("Nothing to save yet.", severity="warning")
            return
        path = pathlib.Path.cwd() / time.strftime("wifi_diag_%Y%m%d-%H%M%S.json")
        with open(path, "w", encoding="utf-8",
                  opener=lambda p, f: os.open(p, f, 0o600)) as handle:
            json.dump(self.report, handle, indent=2)
        self.notify(f"Saved {path}")
