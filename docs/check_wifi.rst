Wi-Fi Signal Monitor
=======================

**File:** ``check_wifi.sh``

Overview
--------

A live, in-place (non-scrolling) terminal dashboard of Wi-Fi RSSI.
Samples the signal once per second, colors the current reading by
quality, and keeps a running min/max/mean/median/stddev over the whole
session. Auto-detects the platform:

- **macOS** -- real dBm via ``wdutil info`` (requires ``sudo``).
- **Linux** -- real dBm via ``iw``/``iwconfig`` (no ``sudo`` needed),
  falling back to ``nmcli``'s 0-100% quality (converted to an
  *approximate* dBm, marked with ``~``) if neither is present.
- **Windows** -- via WSL, Git Bash, MSYS2, or Cygwin. Reads real dBm from
  the Windows WLAN API through ``powershell.exe``. If that fails, falls back
  to ``netsh.exe``, whose 0-100% quality is converted to an approximate
  ``~`` value (English-language Windows only). Native cmd.exe/PowerShell
  can't run this script directly.

The running stats make a one-off dip easy to tell apart from a
chronically weak spot -- point it at a laptop while walking around a
building to find dead zones, decide where to place an access point, or
verify a channel change or antenna adjustment actually helped (falling
stddev = a more stable link).

Signal quality key (RSSI in dBm; closer to 0 is better):

.. list-table::
   :header-rows: 1

   * - Rating
     - Range
   * - Excellent
     - >= -50 dBm
   * - Good
     - -50 to -60 dBm
   * - Fair
     - -60 to -67 dBm
   * - Poor
     - -67 to -75 dBm
   * - Bad
     - < -75 dBm

Stddev is colored on stability instead: <3 dBm green, 3-7 dBm yellow,
>7 dBm red.

Usage
-----

.. code-block:: bash

    sudo ./check_wifi.sh   # macOS, requires root
    ./check_wifi.sh        # Linux/Windows, no sudo needed

Ctrl+C to stop.

Windows
-------

Install `Git for Windows <https://git-scm.com/download/win>`_ and run the
script from Git Bash. WSL and a Linux distribution are not needed. From
PowerShell, use the full path, because plain ``bash`` starts WSL:

.. code-block:: powershell

    & "C:\Program Files\Git\bin\bash.exe" ./check_wifi.sh

Location services are not needed. Only the ``netsh`` fallback (``~`` values)
requires them, under Settings > Privacy & security > Location.

With Location off, the signal value may only refresh when the computer
rejoins the network. A value that never changes does not show that the link
is stable.
