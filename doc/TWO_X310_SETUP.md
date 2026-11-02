# Two X310 radios on one dual-port 10G NIC

## Final requested serial assignments (2026-10-28)

These assignments supersede the earlier topology below:

| Role | PC NIC port | PC address | Radio address | Radio serial |
| --- | --- | --- | --- | --- |
| gNB | enp4s0f0np0 | 192.168.40.1/24 | 192.168.40.2 | 34EEB9C |
| UE | enp4s0f1np1 | 192.168.50.1/24 | 192.168.50.2 | 34EEB9E |

Both modem configurations are pinned to these serial/address pairs. The user
reports both radios currently use 192.168.50.2. To change only 34EEB9C, stop
both modems and run:

```bash
sudo python3 tests/nr-ptrs/repair_x310_gnb_ip.py --apply
```

This validates the existing host routes, verifies UE 34EEB9E, temporarily
routes 192.168.50.2 through the gNB NIC, and verifies serial 34EEB9C before
writing only its `ip-addr3` entry. It reports the write command result, removes
its temporary route/address, and checks that 34EEB9E is still reachable. Then
power-cycle **only 34EEB9C** and verify:

```bash
uhd_find_devices --args="type=x300,addr=192.168.40.2,serial=34EEB9C"
uhd_find_devices --args="type=x300,addr=192.168.50.2,serial=34EEB9E"
```

The repair has three mocked tests (serial protection, cleanup, already-correct
addresses). The user ran the hardware write; the original immediate readback
reported the old address. UHD's X300 implementation reads EEPROM information
from firmware memory, so pre-reboot readback does not verify a new write. The
script now reports successful writing separately from post-power-cycle
verification. Power-cycle 34EEB9C before considering another write. See
[UHD's EEPROM interface](https://github.com/EttusResearch/uhd/blob/v4.11.0.0/host/lib/usrp/x300/x300_mb_eeprom_iface.cpp).
Do not use the old setup helper defaults for this layout.

## Current UE connection and startup fix (2026-10-28)

The UE connection has changed: `192.168.50.2` now routes through
**enp4s0f1np1**, with host source `192.168.50.1`. The topology and helper
defaults below describe the earlier arrangement; do not apply those defaults
to the current cabling. During this check, `192.168.40.2` had no direct radio
route and neither modem was running. The current gNB connection is unverified.

GDB reproduced `uhd::key_error: Invalid mboard index!` in
`device_init()` at the master-clock query. Omitted `RUs` subdevice settings
become empty strings. Passing both empty strings to UHD removed its RX/TX
channel mappings. `radio/USRP/usrp_lib.cpp` now skips null **and empty**
subdevice settings, retaining UHD's default mapping; explicit selections
still apply. Rebuilt with `cmake --build build --target oai_usrpdevif -j 4`.

The same UE command passed hardware initialization under GDB after rebuilding:
184.32 MHz master clock, 46.08 MS/s RX/TX, 3.6192 GHz, RX2 and TX/RX on
daughterboard A. The breakpoint after `trx_start_func()` showed return value
zero. The debugger then stopped the test process; network registration was
not tested. Local traces: `/tmp/nrue-x310-gdb.log` (before) and
`/tmp/nrue-x310-gdb-fixed.log` (after).

The `RUs` block in `ue.conf` overrides CLI radio parameters, including
`--ue-rxgain` and `--ue-txgain`. Its current defaults request RX gain 120
(clipped to the hardware limit after calibration) and TX attenuation 0.
Use RU `max_rxgain`, `att_rx`, and `att_tx` settings to control those values.

## Earlier setup (2026-10-27)

Identified on 2026-10-27: UHD 4.11.0; both NIC ports report 10 Gbit/s.
New gNB radio: serial **34EEB9E**, currently 192.168.40.2, HG FPGA,
reachable through **enp4s0f1np1**. Its old FPGA reports compatibility 13.0;
installed UHD expects 39.x. Original radio serial **34EEB9C** is the
intended UE; its identity on the second NIC port must be verified before
any EEPROM change. The setup helper performs that check.

## Proposed topology

| Role | PC NIC port | PC address | Radio address | Radio serial |
| --- | --- | --- | --- | --- |
| gNB | enp4s0f1np1 | 192.168.40.1/24 | 192.168.40.2 | 34EEB9E |
| UE | enp4s0f0np0 | 192.168.50.1/24 | 192.168.50.2 | 34EEB9C |

Use **SFP port 1 on each radio** for 10G with the existing HG image.
HG port 0 is 1G. Each host interface should have its own subnet; simply
assigning two host addresses does not change radio IPs or resolve two
devices both using 192.168.40.2.

See the [official X3x0 networking and image-loader instructions](https://files.ettus.com/manual/page_usrp_x3x0.html).

## New gNB FPGA update

Stop modem applications. The following command persistently updates the
new gNB radio and should run only after approval for this specific device:

```bash
uhd_image_loader \
  --args="type=x300,addr=192.168.40.2,serial=34EEB9E" \
  --fpga-path=/usr/share/uhd/4.11.0/images/usrp_x310_fpga_HG.bit
```

The local official UHD 4.11 HG bitstream SHA-256 is:
`4002d070832a5c4ae1af506b7c04be9bb226aba05cf7abb8e034b22789c4e1a6`.
Keep power/network connected during loading. After successful loading,
power-cycle the new gNB radio, then verify:

```bash
uhd_usrp_probe --args="type=x300,addr=192.168.40.2,serial=34EEB9E"
```

The update was explicitly approved and **verified active on 2026-10-27**.
The first write finalized successfully, but the post-power-cycle probe
still reported compatibility 13.0. A retry with the same image and
`verify,configure` completed all 121 sectors, finalized and reloaded
successfully. A subsequent `uhd_usrp_probe` exited with code 0 and reported:

```text
serial: 34EEB9E
FW Version: 6.1
FPGA Version: 39.3
FPGA git hash: 881f19d
```

Both UBX-160 v2 daughterboards were detected. This new gNB radio reports
**No GPSDO found**; its clock source should remain internal unless a valid
external reference is supplied. No additional FPGA loading is needed now.

## Configure the two host links and original UE radio

Plan only:

```bash
python3 tests/nr-ptrs/setup_two_x310.py
```

After confirming the physical connections and intended serial numbers,
stop both modems and apply:

```bash
sudo python3 tests/nr-ptrs/setup_two_x310.py --apply
```

If `192.168.40.1` was accidentally assigned to **both** NIC ports, use:

```bash
sudo python3 tests/nr-ptrs/setup_two_x310.py --apply --repair-duplicate-host-ip
```

This explicitly removes only the misplaced `192.168.40.1` address from
the UE-facing interface, preserving the gNB-facing address. It checks that
192.168.40.2 then routes through the gNB port before proceeding. Duplicate
40.x host subnets can otherwise direct discovery to serial 34EEB9C while
the gNB requests 34EEB9E, producing `No USRP Device Found`.

This requires root for NIC changes; the agent cannot run sudo unattended
on this PC because sudo requires a password. The helper sets host MTUs to
9000 and adds only the required host addresses. It refuses unexpected
existing IPv4 addresses rather than removing them (except for the exact
duplicate explicitly selected by `--repair-duplicate-host-ip`). It temporarily routes
192.168.40.2/32 through the UE-facing NIC, verifies serial 34EEB9C, and
changes **only its ip-addr3 EEPROM entry** to 192.168.50.2. Temporary routes
and addresses are removed afterward, restoring gNB reachability through
the first subnet. No FPGA image is flashed by this helper.

Power-cycle the original UE radio after the EEPROM change, then verify:

```bash
ip route get 192.168.40.2
ip route get 192.168.50.2
uhd_find_devices --args="type=x300,addr=192.168.40.2"
uhd_find_devices --args="type=x300,addr=192.168.50.2"
uhd_usrp_probe --args="type=x300,addr=192.168.50.2,serial=34EEB9C"
```

The host IP/MTU settings are runtime-only. Persist them using the host's
network manager once both links are verified. The radio EEPROM IP is
persistent. Avoid setting the same IPv4 subnet on both physical NIC ports.

## Start OAI

gNB config `sdr_addrs` should be:

```text
type=x300,addr=192.168.40.2,serial=34EEB9E
```

Run the gNB with `--gNBs.[0].min_rxtxtime 6` for the software UE. Use this
device selector in the UE command instead of the earlier B205mini selector:

```bash
cd /home/openlab/oai-pilots/build
sudo ./nr-uesoftmodem \
  -O /home/openlab/oai-pilots/targets/PROJECTS/GENERIC-NR-5GC/CONF/ue.conf \
  --usrp-args "type=x300,addr=192.168.50.2,serial=34EEB9C" \
  --ue-nb-ant-rx 1 --ue-nb-ant-tx 1 \
  --band 78 --numerology 1 -r 106 -C 3619200000 --ssb 516 \
  -E --ue-fo-compensation --ue-rxgain 105 --ue-txgain 20 \
  2>&1 | tee /tmp/nrue-x310.log
```

Gains above are starting values, not a measured optimum. X310 calibration
differs from B205mini calibration; inspect actual gain values in startup
logs. Antennas/RF cables use channel A TX/RX and RX2 as in the prior setup.
GPS is optional for ordinary gNB/UE synchronization; select clock/time
sources only when the corresponding references are connected and verified.
