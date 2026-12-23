Wi-Fi diagnostics: design log
=============================

2026-12-22: build instead of adopt
----------------------------------

Requirement: `issue #10 <https://github.com/sancheza/infrastructure/issues/10>`_.
It asks for packet loss to be matched with access point radio counters, channel
overlap across access points, and client address checks, on mixed ASUS, Netgear
and Verizon hardware.

Existing scripts in this repository each cover one part:

.. list-table::
   :header-rows: 1

   * - Script
     - Covers
     - Missing
   * - ``check_wifi.sh``
     - Live signal strength
     - Contention, retransmissions, access points
   * - ``check_latency.py``
     - Loss to one target
     - Several targets, Wi-Fi state
   * - ``wifi_ap_survey.py``
     - Connected devices per access point
     - Channels, counters, address checks

Outside tools, from one web search. Their descriptions were read; none was
installed or tried.

.. list-table::
   :header-rows: 1

   * - Tool
     - Why it does not meet the requirement
   * - `LanFi <https://github.com/zheltukheen/lanfi>`_
     - Mac graphical app; does not read these access points' radio counters
   * - `wifi-channel-analyzer <https://github.com/Ruzen05/wifi-channel-analyzer>`_
     - Channel overlap from client scans only
   * - `wifi-network-analyzer <https://github.com/Ditthtzyriness/wifi-network-analyzer>`_
     - Linux and Android channel scan and security audit
   * - `WiFi Diag Report <https://github.com/hov172/WifDiagReport>`_
     - Mac app for client-side diagnostics
   * - `WiFi Explorer <https://en.wikipedia.org/wiki/WiFi_Explorer>`_
     - Mac scanner; client side only

Decision: a new tool that reuses ``wifi_ap_survey.py`` for access point
discovery and reservations.

2026-12-22: choices
-------------------

.. list-table::
   :header-rows: 1

   * - Choice
     - Reason
   * - Receive rate comes from the access point
     - ``system_profiler`` reports only the send rate
   * - No channel busy figure from ASUS
     - ``iwpriv stat`` output has none
   * - Cached neighbor list only
     - A new scan takes the radio off its channel
   * - Verizon and Netgear channels read from their settings pages
     - Their radio counters were not examined
