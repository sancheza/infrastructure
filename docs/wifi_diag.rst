Find why Wi-Fi drops or stalls
==============================

``wifi_diag.py`` shows why a connection loses packets or stalls when the signal
looks strong.

.. list-table::
   :stub-columns: 1

   * - You will
     - Know whether the problem is your Wi-Fi link, one device, or the internet
       side, and what to change
   * - What changes
     - No settings. Reading connected devices adds entries to the access
       point's kernel log.
   * - Where it runs
     - On the computer that has the problem, in the room where it happens

What it does
------------

.. list-table::
   :header-rows: 1

   * - Order
     - Action
   * - 1
     - Finds access points (settings file, or a scan of the local /24)
   * - 2
     - Reads ASUS radios and connected devices over SSH, and Verizon and Netgear
       channels through their web login
   * - 3
     - Reads this computer's link, IP setup and address table, then counts
       failed packets for 60 seconds
   * - 4
     - With a spot test: pings the router, DNS server, access points and an
       internet address at once, and reads the radios before, during and after
   * - 5
     - Lists findings, worst first, and suggests channels from the networks
       each access point hears

Terms
-----

.. list-table::
   :header-rows: 1

   * - Term
     - Meaning
   * - Access point
     - A router or other box that provides Wi-Fi
   * - Channel and width
     - The slice of radio spectrum a radio uses
   * - Overlap
     - Two access points using some of the same spectrum
   * - Failed packets
     - Share of packets an access point sent that did not arrive
   * - Spot test
     - A short ping test of several targets at the same time

Before you begin
----------------

.. list-table::
   :header-rows: 1

   * - Check
     - How
     - If it fails
   * - Python 3.11 or later
     - ``python3 --version``
     - Install a newer Python
   * - Libraries installed
     - ``pip install -r requirements.txt``
     - Use a virtual environment
   * - SSH key login to each ASUS access point
     - ``ssh admin@<access-point-address> true``
     - Enable SSH and add your key on the access point

Replace ``<access-point-address>`` with your access point's address.

Step 1. Add your settings (optional)
------------------------------------

**Goal:** give access points your own names. Skip this to use discovery.

.. code-block:: console

   $ cp wifi_diag.example.toml wifi_diag.toml

Edit ``wifi_diag.toml``. Use ``type = "manual"`` for Netgear, Verizon and other
access points the tool cannot read, and ``type = "verizon"`` for Verizon
routers and extenders, and ``type = "netgear"`` for Netgear routers. They are
read with ``VERIZON_PASSWORD`` and ``NETGEAR_PASSWORD`` from ``.env``.
Git ignores this file.

To add their channels, run the dashboard, highlight a "channels not entered"
finding and press ``c``. Pick the channel and width shown on the access point's
admin page, then **Save**. They are kept in ``wifi_diag_channels.json``, which
git ignores.

Step 2. Check what will be contacted
------------------------------------

**Goal:** see the plan. Nothing is contacted.

.. code-block:: console

   $ ./wifi_diag.py --dry-run --spot-test

**You should see** (without a settings file):

.. code-block:: text

   Would scan the local /24 for access points, then read each.
   Would read this computer's Wi-Fi link, IP settings and ARP table.
   Would ping router, DNS server, access points and 1.1.1.1 for 30s.

Step 3. Run a spot test
-----------------------

**Goal:** capture the problem while it happens.

On macOS, to include channel busy time, run ``sudo -v`` first in the same
window. Run the tool without ``sudo``.

.. code-block:: console

   $ ./wifi_diag.py --spot-test --duration 60

**You should see** a progress panel with six steps, then the Spot test tab.

**If an access point shows "could not be read":** repeat the SSH check in
"Before you begin".

Step 4. Read the result
-----------------------

.. list-table::
   :header-rows: 1

   * - Verdict
     - Meaning
     - Next
   * - No significant loss
     - Every target lost under 2%
     - Run again when the problem is happening
   * - Loss on the local Wi-Fi hop
     - The router and other local targets lose packets together
     - Fix channel overlap or interference
   * - Loss to one device
     - One local target loses packets
     - Check that device and its cable or wireless backhaul
   * - Loss to some local devices
     - Several local targets lose packets, not the router as part of a group
     - Check what those devices share
   * - Loss upstream of the router
     - Only the internet address loses packets
     - Contact your internet provider
   * - No replies
     - Nothing answered
     - Check that you are connected

Then open the Findings tab and highlight a row to read its fix.

.. list-table:: When a finding appears
   :header-rows: 1

   * - Measurement
     - Warning
     - Critical
   * - Failed packets
     - 10%
     - 25%
   * - Channel busy
     - 50%
     - 70%
   * - Overlapping radios where the plan says ``Try``
     - Yes
     -
   * - Signal -65 dBm or better, on a radio that is failing packets
     - Yes
     -
   * - Signal -65 dBm or better, with packet loss or a busy channel
     -
     - Always
   * - Receiving at 12 Mbps or less while sending at 100 Mbps or more
     - Idle link
     - During a spot test

A channel set to Auto is listed as information. An overlap between your own
routers is a warning only when the channel plan suggests a change; otherwise it
is information that says why to leave it.

Channel suggestions
~~~~~~~~~~~~~~~~~~~

A warning says when more of your own transmitters are within strong reach of one
spot than there are channels: 3 on 2.4 GHz, 2 on 5 GHz at 80 MHz (6 with
``allow_dfs``, or when one of your radios already uses a radar-checked channel). Name camera and sensor hubs in ``my_hubs``.

Open the Channel plan tab and highlight a row to see why.

.. list-table::
   :header-rows: 1

   * - What to do
     - Meaning
   * - ``Try channel N``
     - N is less crowded and a device is losing data
   * - ``Could try N``
     - N is less crowded; nothing measured is wrong
   * - ``Keep``
     - No other channel is clearly better
   * - ``Can't tell``
     - No list of nearby networks

Press ``n`` first to have the ASUS access points scan for nearby networks; their devices may stall
for a few seconds. The E3200 and Fios router list nearby networks on their
settings page; lists older than 7 days are ignored. The tool never changes a
channel.

Step 5. Compare before and after a change
-----------------------------------------

**Goal:** confirm a change helped.

.. code-block:: console

   $ ./wifi_diag.py --spot-test --json > wifi_diag_before.json

Change the setting on the access point, then:

.. code-block:: console

   $ ./wifi_diag.py --spot-test --json > wifi_diag_after.json

**You should see** two files. Compare ``spot_test`` and ``findings`` in each.
Failed packets are measured over the spot test, or over 60 seconds without
one. Every device on the ASUS radios also gets about 300 full-size pings in 15
seconds: a device losing 2% or more is a warning (10% or more is critical), with
its signal and speed. A device that moved between access points twice or more in
the last hour is a warning. The average since the access point
started is shown as information. A radio that sends under 100 packets has too
little traffic to judge.

Clean up
--------

.. code-block:: console

   $ rm wifi_diag_2*.json wifi_diag_before.json wifi_diag_after.json

The reports hold network names and addresses.

Troubleshooting
---------------

.. list-table::
   :header-rows: 1

   * - Symptom
     - Cause
     - Fix
   * - ``could not be read``
     - SSH login failed
     - Add your SSH key; do not run the tool with ``sudo``
   * - No "Channel busy" on macOS
     - No administrator session
     - Run ``sudo -v``, then the tool
   * - ``channels not entered``
     - Not an ASUS access point
     - Press ``c`` in the dashboard
   * - ``not found on any readable access point``
     - You are connected to an access point the tool cannot read
     - Expected for Netgear and Verizon
   * - Address differs from the reservations
     - The device and its reservation do not match
     - Fix the reservation or the device's address
   * - ``Reservation service not used``
     - No token, or the service did not answer
     - Set ``MACADDR_SERVICE_READ_TOKEN``; check the address in
       ``wifi_diag.toml``

Reference
---------

.. list-table:: Options
   :header-rows: 1

   * - Option
     - Effect
   * - ``--spot-test``
     - Ping all targets
   * - ``--duration SECONDS``
     - Spot test length (default 30)
   * - ``--interval SECONDS``
     - Time between pings (default 0.2, minimum 0.1)
   * - ``--report``
     - Print findings and channel plan
   * - ``--json``
     - Print the full report
   * - ``--scan``
     - With ``--report`` or ``--json``, scan for nearby networks first
   * - ``--watch SECONDS``
     - Time to count failed packets without a spot test (default 60, 0 skips)
   * - ``--routers ADDRESSES``
     - Read only these ASUS access points
   * - ``--config FILE``
     - Use another settings file
   * - ``--dry-run``
     - List what would be contacted

.. list-table:: Dashboard keys
   :header-rows: 1

   * - Key
     - Action
   * - ``r``
     - Refresh
   * - ``s``
     - Spot test
   * - ``n``
     - Scan for nearby networks
   * - ``c``
     - Enter channels for access points the tool cannot read
   * - ``e``
     - Save the report as JSON in the current folder
   * - ``?``
     - Help: getting started, results, keys, columns
   * - ``q``
     - Quit

Exit status: 0 finished, 1 settings or library error, 2 wrong option.

Limits
------

* Channel busy time comes only from macOS; the ASUS counters read here do not
  include it.
* Verizon and Netgear connected devices and failed packets are not read. A
  Netgear radio set to Auto is not read; enter it with ``c``.
* Extenders are not discovered over MoCA or IPv6.
* Addresses are checked against the reservation service when
  ``reservation_service`` is set. Device names come from the service's full
  list. A copy is saved in ``~/.cache/macaddr-reservations/`` and used when the
  service cannot be reached; without a copy, the reservations file is used.
  Only addresses this computer has recently seen are checked, and live DHCP
  leases are not read.
* DFS status has no column.
* macOS hides the access point's radio address (BSSID). The tool takes it from
  the access point, so it is blank on access points the tool cannot read, and a
  move between two access points on the same channel may go unnoticed.
* The Linux client checks are not verified.

Related page
------------

:doc:`wifi_diag_design`
