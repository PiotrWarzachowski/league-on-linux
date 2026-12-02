#!/bin/sh
# system_profiler for the Darling prefix: reports the selected GPU presentation
# and host-backed screens/network for the data types queried at startup. The hardware
# and software overviews come from the guest's own IOKit, sysctl and sw_vers, so they
# match what other APIs report (including a configure-darling-platform.py override).
# The audio devices are the ones CoreAudio presents for the same profile.
# Installed as /usr/sbin/system_profiler by tools/install-darling-system-profiler.py.
host=${RCLOL_SYSTEM_ROOT:-/Volumes/SystemRoot}
xml=0
json=0
types=
while [ $# -gt 0 ]; do
 case "$1" in
  -xml) xml=1;;
  -json) json=1;;
  -detailLevel|-timeout) shift;;
  -listDataTypes) printf 'Available Datatypes:\nSPAirPortDataType\nSPAudioDataType\nSPDisplaysDataType\nSPEthernetDataType\nSPHardwareDataType\nSPSoftwareDataType\nSPStorageDataType\n'; exit 0;;
  SP*DataType) types="$types $1";;
 esac
 shift
done
[ -n "$types" ] || types=" SPHardwareDataType SPSoftwareDataType SPDisplaysDataType SPEthernetDataType SPAirPortDataType SPAudioDataType SPStorageDataType"

escape() { sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

pci_name() { # vendor device (hex without 0x) -> "Vendor Model"
 for ids in "$host/usr/share/hwdata/pci.ids" "$host/usr/share/misc/pci.ids"; do
  [ -r "$ids" ] || continue
  awk -v v="$1" -v d="$2" '
   /^[0-9a-f][0-9a-f][0-9a-f][0-9a-f]  / { found = ($1 == v); if (found) { vendor = $0; sub(/^[0-9a-f]+  /, "", vendor) } next }
   found && /^\t[0-9a-f][0-9a-f][0-9a-f][0-9a-f]  / && $1 == d { model = $0; sub(/^\t[0-9a-f]+  /, "", model); exit }
   END {
    if (v == "1002") vendor = "AMD"; else if (v == "10de") vendor = "NVIDIA"; else if (v == "8086") vendor = "Intel"
    if (match(model, /\[[^]]*\]/)) model = substr(model, RSTART + 1, RLENGTH - 2)
    if (vendor != "" && model != "") print vendor " " model; else if (vendor != "") print vendor " Graphics"
   }' "$ids"
  return
 done
 case "$1" in
  1002) echo 'AMD Graphics';;
  10de) echo 'NVIDIA Graphics';;
  8086) echo 'Intel Graphics';;
  *) echo 'Display';;
 esac
}

# A field of the NVIDIA driver's /proc information file ("Model: \t\t NVIDIA
# GeForce ..."). macOS's BSD sed reads "\t" in a bracket as a backslash and a t,
# so strip the tabs and spaces in awk, which understands \t everywhere.
nvidia_field() { # label file
 awk -v want="$1" 'index($0, want ":") == 1 {
  value = substr($0, length(want) + 2); gsub(/^[ \t]+|[ \t]+$/, "", value); print value; exit
 }' "$2" 2>/dev/null
}

valid_vram() { # positive decimal MB, bounded so the shell test cannot overflow
 case "$1" in ''|*[!0-9]*) return 1;; esac
 [ "${#1}" -le 7 ] && [ "$1" -gt 0 ] && [ "$1" -le 1048576 ]
}

card_vram_bytes() { # amdgpu's mem_info_vram_total in bytes, 0 when absent or not a number
 v=$(cat "$1/device/mem_info_vram_total" 2>/dev/null) || v=
 case "$v" in ''|*[!0-9]*) echo 0;; *) echo "$v";; esac
}

# True when the AMD card $1 sits beside the host's discrete GPU: an NVIDIA card, or an
# AMD card with more VRAM (an APU's carve-out is far smaller than a dGPU's memory).
# The mac name then presents it as the MacBookPro16,1's integrated UHD Graphics 630, so
# an APU + dGPU host shows the Mac's pair instead of two Radeon Pro 5500Ms. Same rule as
# presentedAsIntegrated in patches/iokitd.patch and patches/metal.patch.
presented_as_integrated() {
 [ "$(sed 's/^0x//' "$1/device/vendor" 2>/dev/null)" = 1002 ] || return 1
 own_device=$(sed 's/^0x//' "$1/device/device" 2>/dev/null)
 own_vram=$(card_vram_bytes "$1")
 for other in "$host"/sys/class/drm/card[0-9] "$host"/sys/class/drm/card[0-9][0-9]; do
  [ -r "$other/device/vendor" ] && [ -r "$other/device/device" ] || continue
  other_vendor=$(sed 's/^0x//' "$other/device/vendor"); other_device=$(sed 's/^0x//' "$other/device/device")
  [ "$other_vendor" = 1002 ] && [ "$other_device" = "$own_device" ] && continue
  [ "$other_vendor" = 10de ] && return 0
  if [ "$other_vendor" = 1002 ] &&
     awk -v a="$(card_vram_bytes "$other")" -v b="$own_vram" 'BEGIN { exit !(a + 0 > b + 0) }'; then
   return 0
  fi
 done
 return 1
}

displays() { # vendor|device|vram MB or empty|name|bus|mac identity|display owner
 # HOST reports the host card. COMPAT is the default MacBookPro16,1 presentation,
 # selected by tools/system.prop; it only changes the reported identity, never
 # the host, the driver, or the GPU that actually presents frames. The mac name
 # presents Intel, and an AMD card beside the discrete GPU, as the
 # MacBookPro16,1's UHD Graphics 630 and the discrete
 # vendors (AMD, NVIDIA) as its Radeon Pro 5500M, like iokitd and Metal do: no
 # Mac that runs macOS 15 has an NVIDIA GPU.
 # Run outside the launcher, nothing is handed over: read the installed profile.
 # A shell that sets only RCLOL_PLATFORM_PROFILE (a guest Terminal, a probe)
 # still takes that profile's gpu.* values from the installed file, as the
 # launcher does, so the report agrees with Metal and iokitd. The launcher's
 # own Metal variables come next, then the host card.
 prop=${RCLOL_SYSTEM_PROP:-/private/etc/darling-system.prop}
 if [ -r "$prop" ]; then
  if [ -z "${RCLOL_PLATFORM_PROFILE:-}" ]; then
   RCLOL_PLATFORM_PROFILE=$(sed -n 's/^profile=//p' "$prop" | tail -n 1)
   case "$RCLOL_PLATFORM_PROFILE" in host|compat) ;; *) RCLOL_PLATFORM_PROFILE=compat;; esac
  fi
  case "$RCLOL_PLATFORM_PROFILE" in
   host|compat)
    [ -n "${RCLOL_GPU_NAME:-}" ] || RCLOL_GPU_NAME=$(sed -n "s/^$RCLOL_PLATFORM_PROFILE\.gpu\.name=//p" "$prop" | tail -n 1)
    [ -n "${RCLOL_GPU_VRAM_MB:-}" ] || RCLOL_GPU_VRAM_MB=$(sed -n "s/^$RCLOL_PLATFORM_PROFILE\.gpu\.vram=//p" "$prop" | tail -n 1);;
  esac
 fi
 profile=${RCLOL_PLATFORM_PROFILE:-compat}
 gpu_mode=${RCLOL_GPU_NAME:-}
 if [ -z "$gpu_mode" ]; then
  case "${DARLING_METAL_MAC_GPU_NAME:-}" in '') ;; 0) ;; *) gpu_mode=mac;; esac
 fi
 [ -n "$gpu_mode" ] || gpu_mode=${DARLING_METAL_GPU_NAME:-}
 [ -n "$gpu_mode" ] || gpu_mode=host
 mac_gpu_profile=0
 [ "$gpu_mode" = mac ] && mac_gpu_profile=1
 profile_vram=${RCLOL_GPU_VRAM_MB:-}
 [ -n "$profile_vram" ] || profile_vram=${DARLING_METAL_VRAM_MB:-}
 case "$profile_vram" in host) profile_vram=;; esac
 valid_vram "$profile_vram" || profile_vram=
 host_vram=${RCLOL_HOST_GPU_VRAM_MB:-}
 valid_vram "$host_vram" || host_vram=
 if [ "$profile" = compat ] && [ "$mac_gpu_profile" = 1 ]; then
  load_platform
  if [ "$(platform model)" = MacBookPro16,1 ]; then
   # The overview describes the complete model, unlike Metal/IOKit's list of
   # available rendering devices. Do not add this pair to host-name overrides
   # or to other models. The discrete GPU owns the compatibility display tree;
   # this is a presentation relationship, not a claim about host connector wiring.
   pair_vram=$profile_vram
   if [ -z "$pair_vram" ]; then
    # Preserve gpu.vram=host / DARLING_METAL_VRAM_MB behaviour: use the largest
    # dedicated host heap, not a small APU carve-out, when no size is configured.
    pair_vram=0
    for card in "$host"/sys/class/drm/card[0-9] "$host"/sys/class/drm/card[0-9][0-9]; do
     card_vendor=$(sed 's/^0x//' "$card/device/vendor" 2>/dev/null)
     case "$card_vendor" in 1002|10de) ;; *) continue;; esac
     candidate=$(card_vram_bytes "$card" | awk '{ printf "%d", $1 / 1048576 }')
     if [ "$card_vendor" = 10de ] && ! valid_vram "$candidate"; then candidate=$host_vram; fi
     if valid_vram "$candidate" && [ "$candidate" -gt "$pair_vram" ]; then pair_vram=$candidate; fi
    done
    valid_vram "$pair_vram" || pair_vram=4096
   fi
   echo '8086|3e9b||Intel UHD Graphics 630|builtin|1|none'
   echo "1002|7340|$pair_vram|AMD Radeon Pro 5500M|pcie|1|all"
   return
  fi
 fi
 first_card=
 for card in "$host"/sys/class/drm/card[0-9] "$host"/sys/class/drm/card[0-9][0-9]; do
  [ -r "$card/device/vendor" ] || continue
  vendor=$(sed 's/^0x//' "$card/device/vendor"); device=$(sed 's/^0x//' "$card/device/device")
  vram=
  if [ -r "$card/device/mem_info_vram_total" ]; then
   vram=$(awk '{ printf "%d", $1 / 1048576 }' "$card/device/mem_info_vram_total")
  fi
  # The host value comes from nvidia-smi for a single NVIDIA GPU; other cards must not inherit it.
  if [ -z "$vram" ] && [ "$vendor" = 10de ]; then vram=$host_vram; fi
  [ -n "$profile_vram" ] && vram=$profile_vram
  name=; bus=builtin
  if [ "$vendor" = 10de ] && [ -r "$card/device/uevent" ]; then
   slot=$(sed -n 's/^PCI_SLOT_NAME=//p' "$card/device/uevent" | head -n 1)
   if [ -n "$slot" ] && [ -r "$host/proc/driver/nvidia/gpus/$slot/information" ]; then
    name=$(nvidia_field Model "$host/proc/driver/nvidia/gpus/$slot/information")
    nv_bus=$(nvidia_field 'Bus Type' "$host/proc/driver/nvidia/gpus/$slot/information")
    [ "$nv_bus" = PCIe ] && bus=pcie
   fi
  fi
  [ -n "$name" ] || name=$(pci_name "$vendor" "$device"); [ -n "$name" ] || name="Display"
  mac_identity=0
  if [ "$mac_gpu_profile" = 1 ]; then
   [ "$vendor" = 1002 ] && presented_as_integrated "$card" && vendor=8086
   case "$vendor" in
    1002|10de) vendor=1002; device=7340; name='AMD Radeon Pro 5500M'
          valid_vram "$vram" || vram=4096
          bus=pcie; mac_identity=1;;
    8086) vendor=8086; device=3e9b; name='Intel UHD Graphics 630'
          vram=; bus=builtin; mac_identity=1;;
   esac
  elif [ "$gpu_mode" != host ]; then
   name=$gpu_mode
  fi
  owner=${card##*/}
  if [ -z "$first_card" ]; then first_card=$card; owner=first:$owner; fi
  echo "$vendor|$device|$vram|$name|$bus|$mac_identity|$owner"
 done
}

vram_text() {
 # macOS prints dedicated 4096 MB as "4 GB", but shared 1536 MB stays in MB.
 awk -v mb="$1" 'BEGIN { if (mb >= 1024 && mb % 1024 == 0) printf "%d GB", mb / 1024; else printf "%d MB", mb }'
}

gpu_fields() { # label|XML key|value; the enclosing loop supplies the GPU row
 echo "Chipset Model|sppci_model|$name"
 echo 'Type|sppci_device_type|spdisplays_gpu'
 echo "Bus|sppci_bus|spdisplays_$bus"
 if [ "$mac_identity" = 1 ] && [ "$vendor" = 1002 ]; then
  echo 'PCIe Lane Width|spdisplays_pcie_width|x16'
 fi
 if [ "$mac_identity" = 1 ] && [ "$vendor" = 8086 ]; then
  echo 'VRAM (Dynamic, Max)|spdisplays_vram_shared|1536 MB'
 elif [ -n "$vram" ]; then
  echo "VRAM (Total)|spdisplays_vram|$(vram_text "$vram")"
 fi
 case "$vendor" in
  # The values macOS writes for these vendors; the text report localizes them
  # as "AMD (0x1002)", "NVIDIA (0x10de)" and "Intel".
  1002) echo 'Vendor|spdisplays_vendor|sppci_vendor_amd';;
  10de) echo 'Vendor|spdisplays_vendor|sppci_vendor_Nvidia';;
  8086) echo 'Vendor|spdisplays_vendor|Intel';;
  *) echo "Vendor|spdisplays_vendor|${name%% *} (0x$vendor)";;
 esac
 echo "Device ID|spdisplays_device-id|0x$device"
 if [ "$mac_identity" = 1 ]; then
  [ "$vendor" = 8086 ] && revision=0002 || revision=0040
  echo "Revision ID|spdisplays_revision-id|0x$revision"
  # The Radeon Pro 5500M's VBIOS part number; the integrated GPU has no ROM.
  [ "$vendor" != 1002 ] || echo 'ROM Revision|spdisplays_rom-revision|113-D3220E-190'
  echo 'Automatic Graphics Switching|spdisplays_automatic_graphics_switching|spdisplays_supported'
  echo 'gMux Version|spdisplays_gmux-version|5.0.0'
 fi
 echo 'Metal Support|spdisplays_mtlgpufamilysupport|spdisplays_metal3'
}

screens() { # display ID|connector|width|height|main|mirror|internal|name|refresh Hz
 # X11Display.m builds NSScreen from active XRandR CRTC geometry, primary first;
 # CGDisplayPixelsWide/High use that frame and backingScaleFactor is 1.0. Query
 # the same server, not the MacBook's nominal 3072x1920 Retina panel or sysfs
 # "modes" (supported, not current sizes). Match NSScreen's output-index IDs,
 # including gaps for inactive outputs. The separate
 # process cannot observe an application's private emulated fullscreen mode.
 # Darling execve dispatches host ELF tools directly; no guest probe is needed.
 # Missing xrandr / an inaccessible X server means unknown geometry: omit it,
 # rather than invent a panel, a Retina scale or automatic brightness support.
 # macOS names a display after the EDID monitor name descriptor (0xFC), e.g.
 # "PL3466WQ"; --verbose carries each output's EDID, also for connectors whose
 # X name differs from the DRM one. Without a name, keep "Display N".
 # The refresh rate is the current mode's, like X11Display's display modes:
 # the "v: ... clock" line of the *current mode with --verbose, or the starred
 # rate of the short listing. An unknown rate stays empty.
 randr="$host/usr/bin/xrandr"
 [ -x "$randr" ] || randr="$host/run/current-system/sw/bin/xrandr"
 [ -x "$randr" ] || return 0
 # X11Display also retries :0 when the inherited DISPLAY cannot be opened.
 geometry=$("$randr" --verbose --current 2>/dev/null) ||
  geometry=$(DISPLAY=:0 "$randr" --verbose --current 2>/dev/null) || return 0
 printf '%s\n' "$geometry" | awk '
  function edid_name(hex,   d, k, b, j, c, out) {
   for (k = 0; k + 1 < length(hex); k += 2)
    b[k / 2] = (index("0123456789abcdef", substr(hex, k + 1, 1)) - 1) * 16 + index("0123456789abcdef", substr(hex, k + 2, 1)) - 1
   for (d = 54; d <= 108; d += 18) {
    if (b[d] != 0 || b[d + 1] != 0 || b[d + 2] != 0 || b[d + 3] != 252) continue
    out = ""
    for (j = d + 5; j < d + 18; j++) {
     c = b[j]
     if (c == 10 || c < 32 || c > 126) break
     out = out sprintf("%c", c)
    }
    sub(/ +$/, "", out); gsub(/[|]/, "", out)
    return out
   }
   return ""
  }
  inedid && NF == 1 && $1 ~ /^[0-9a-fA-F]+$/ { edid[id] = edid[id] tolower($1); next }
  { inedid = 0 }
  $1 == "EDID:" { inedid = 1; next }
  id && $1 ~ /^[0-9]+x[0-9]+/ && /[*]current/ { vclock = 1; next }
  vclock && $1 == "v:" { rate = $NF; sub(/Hz$/, "", rate); if (rate ~ /^[0-9.]+$/) hz[id] = rate; vclock = 0; next }
  $1 == "h:" { next }
  { vclock = 0 }
  id && $1 ~ /^[0-9]+x[0-9]+$/ && !(id in hz) {
   for (i = 2; i <= NF; i++) if ($i ~ /^[0-9.]+[*]/) { rate = $i; sub(/[*].*$/, "", rate); hz[id] = rate }
  }
  $2 == "connected" || $2 == "disconnected" {
   id++
   for (i = 3; i <= NF; i++) {
    if ($i ~ /^[0-9]+x[0-9]+[+-][0-9]+[+-][0-9]+$/) {
     n++; ids[n] = id; ports[n] = $1; rect[n] = $i
     split($i, size, /[x+-]/); widths[n] = size[1]; heights[n] = size[2]
     if ($3 == "primary") primary = n
     break
    }
   }
  }
  END {
   if (!primary) primary = 1
   for (pass = 1; pass <= 2; pass++) for (i = 1; i <= n; i++) {
    if ((pass == 1) != (i == primary)) continue
    mirror = "off"
    for (j = 1; j <= n; j++) if (i != j && rect[i] == rect[j]) mirror = "on"
    internal = (ports[i] ~ /^(eDP|LVDS|DSI)(-|[0-9]|$)/) ? "internal" : ""
    name = edid_name(edid[ids[i]])
    if (name == "") name = "Display " ids[i]
    rate = (ids[i] in hz) ? sprintf("%.2f", hz[ids[i]]) : ""
    printf "%d|%s|%d|%d|%s|%s|%s|%s|%s\n", ids[i], ports[i], widths[i], heights[i], (i == primary) ? "yes" : "no", mirror, internal, name, rate
   }
  }'
}

screens_for_gpu() {
 [ "$owner" != none ] || return 0
 printf '%s\n' "$screen_rows" | while IFS='|' read -r sid connector width height main mirror internal sname hz; do
  [ -n "$sid" ] || continue
  if [ "$owner" != all ]; then
   # Attribute connectors to their DRM card when the names agree. Xwayland and
   # proprietary drivers can expose logical names with no DRM match; keep those
   # on the first card only instead of duplicating every display on every GPU.
   screen_card=
   for gpu in "$host"/sys/class/drm/card[0-9] "$host"/sys/class/drm/card[0-9][0-9]; do
    if [ -e "$gpu-$connector" ]; then screen_card=${gpu##*/}; break; fi
   done
   case "$owner" in
    first:*) [ -z "$screen_card" ] || [ "$screen_card" = "${owner#first:}" ] || continue;;
    *) [ "$screen_card" = "$owner" ] || continue;;
   esac
  fi
  echo "$sid|$connector|$width|$height|$main|$mirror|$internal|$sname|$hz"
 done
}

# macOS 15.5 stores a named external resolution as a key that the Displays
# reporter's Localizable table turns into the Resolution line; other sizes
# stay "W x H". The keys and English strings are SPDisplaysReporter's.
resolution_key() { # width height
 case "$1x$2" in
  640x480) echo spdisplays_vga;; 1280x720) echo spdisplays_720p;; 1366x768) echo spdisplays_wxga;;
  1440x900) echo spdisplays_wxgaplus;; 1600x1200) echo spdisplays_uxga;;
  1920x1080) echo spdisplays_1080p;; 1920x1200) echo spdisplays_wuxga;;
  2560x1080) echo spdisplays_uwuxga;; 2560x1440) echo spdisplays_qhd;; 3200x1800) echo spdisplays_qhdplus;;
  3440x1440) echo spdisplays_uwqhd;; 3840x1600) echo spdisplays_uw4k;; 3840x2160) echo spdisplays_2160p;;
  3840x2400) echo spdisplays_wquxga;; 4096x2160) echo spdisplays_cinema4k;;
  5120x2880) echo spdisplays_5k-uhgplus;; 7680x4320) echo spdisplays_8k-uhd;;
  *) echo "$1 x $2";;
 esac
}

resolution_text() { # key -> the English text macOS prints
 case "$1" in
  spdisplays_vga) echo '640 x 480 (VGA/SD Video Graphics Array/Standard Definition)';;
  spdisplays_720p) echo '1280 x 720 @ 60Hz (720p HD - High Definition)';;
  spdisplays_wxga) echo '1366 x 768 (WSGA - Wide eXtended Graphics Array)';;
  spdisplays_wxgaplus) echo '1440 x 900 (Widescreen eXtended Graphics Array Plus)';;
  spdisplays_uxga) echo '1600 x 1200 (UXGA - Ultra eXtended Graphics Array)';;
  spdisplays_1080p) echo '1920 x 1080 (1080p FHD - Full High Definition)';;
  spdisplays_wuxga) echo '1920 x 1200 (WUXGA - Widescreen Ultra eXtended Graphics Array)';;
  spdisplays_uwuxga) echo '2560 x 1080 (UW-UXGA - Ultra Wide - Ultra Extended Graphics Array)';;
  spdisplays_qhd) echo '2560 x 1440 (QHD/WQHD - Wide Quad High Definition)';;
  spdisplays_qhdplus) echo '3200 x 1800 (QHD+ - Wide Quad Extended Graphics Array Plus)';;
  spdisplays_uwqhd) echo '3440 x 1440 (UWQHD - Ultra-Wide Quad HD)';;
  spdisplays_uw4k) echo '3840 x 1600 (Ultra-wide 4K)';;
  spdisplays_2160p) echo '3840 x 2160 (2160p/4K UHD 1 - Ultra High Definition)';;
  spdisplays_wquxga) echo '3840 x 2400 (WQUXGA - Wide Quad Ultra eXtended Graphics Array)';;
  spdisplays_cinema4k) echo '4096 x 2160 (DCI/Cinema 4K)';;
  spdisplays_5k-uhgplus) echo '5120 x 2880 (5K/UHD+ - Ultra High Definition Plus)';;
  spdisplays_8k-uhd) echo '7680 x 4320 (4320p/8K UHD 2 - 8K Ultra High Definition)';;
  *) echo "$1";;
 esac
}

connection_type() { # the GPU row's identity and the display's XRandR connector
 # Every MacBookPro16,1 port is Thunderbolt 3, which carries DisplayPort to
 # the Radeon's framebuffers; an HDMI or DVI monitor still connects through a
 # DisplayPort adapter. Host identities keep the host connector's kind, in
 # the Displays reporter's dongle-type vocabulary.
 if [ "$mac_identity" = 1 ]; then echo spdisplays_displayport_dongletype_dp; return; fi
 case "$connector" in
  DP*|DisplayPort*) echo spdisplays_displayport_dongletype_dp;;
  HDMI*|DVI*) echo spdisplays_displayport_dongletype_dvi;;
  VGA*) echo spdisplays_displayport_dongletype_vga;;
 esac
}

# A display row in macOS 15.5's order. Labels starting with "_" are XML-only,
# like the _spdisplays_* keys system_profiler hides from its text report.
# X11 screens are 24-bit TrueColor at backingScaleFactor 1.0, so the UI looks
# like the pixel size. An external display (every display of a MacBook in
# clamshell mode) can rotate and has no ambient light sensor; serial numbers
# are left out.
screen_fields() {
 if [ "$internal" = internal ]; then
  echo 'Display Type|spdisplays_display_type|spdisplays_LCD'
  echo "Resolution|spdisplays_pixelresolution|$width x $height"
 else
  echo "_pixels|_spdisplays_pixels|$width x $height"
  echo "Resolution|spdisplays_pixelresolution|$(resolution_key "$width" "$height")"
  if [ -n "$hz" ]; then
   echo "_resolution|_spdisplays_resolution|$width x $height @ ${hz}Hz"
   echo "UI Looks like|spdisplays_resolution|$width x $height @ ${hz}Hz"
  fi
 fi
 echo 'Framebuffer Depth|spdisplays_depth|CGSThirtytwoBitColor'
 [ "$main" != yes ] || echo 'Main Display|spdisplays_main|spdisplays_yes'
 echo "Mirror|spdisplays_mirror|spdisplays_$mirror"
 echo 'Online|spdisplays_online|spdisplays_yes'
 if [ "$internal" = internal ]; then
  echo 'Connection Type|spdisplays_connection_type|spdisplays_internal'
 else
  echo 'Rotation|spdisplays_rotation|spdisplays_supported'
  echo 'Automatically Adjust Brightness|spdisplays_ambient_brightness|spdisplays_no'
  type=$(connection_type)
  [ -z "$type" ] || echo "Connection Type|spdisplays_connection_type|$type"
 fi
}

fields_xml() {
 while IFS='|' read -r label key value; do
  printf '    <key>%s</key><string>%s</string>\n' "$key" "$(printf '%s' "$value" | escape)"
 done
}

fields_text() {
 while IFS='|' read -r label key value; do
  case "$label" in _*) continue;; esac
  case "$value" in
   spdisplays_gpu) value=GPU;; spdisplays_pcie) value=PCIe;; spdisplays_builtin) value=Built-In;;
   spdisplays_supported) value=Supported;; spdisplays_metal3) value='Metal 3';;
   spdisplays_LCD) value=LCD;; spdisplays_yes) value=Yes;; spdisplays_off) value=Off;;
   spdisplays_on) value=On;; spdisplays_internal) value=Internal;;
   spdisplays_no) value=No;; CGSThirtytwoBitColor) value='24-Bit Color (ARGB8888)';;
   spdisplays_displayport_dongletype_dp) value=Thunderbolt/DisplayPort;;
   spdisplays_displayport_dongletype_dvi) value='DVI or HDMI';;
   spdisplays_displayport_dongletype_vga) value='Analog VGA or Analog Over DVI-I';;
   sppci_vendor_amd) value='AMD (0x1002)';; sppci_vendor_Nvidia) value='NVIDIA (0x10de)';;
   spdisplays_*) [ "$key" != spdisplays_pixelresolution ] || value=$(resolution_text "$value");;
  esac
  printf '%s%s: %s\n' "$1" "$label" "$value"
 done
}

display_report() { # text|xml
 screen_rows=$(screens)
 displays | while IFS='|' read -r vendor device vram name bus mac_identity owner; do
  panels=$(screens_for_gpu)
  if [ "$1" = xml ]; then
   echo '   <dict>'
   # macOS names a known GPU's item after its Localizable key, as the M1's
   # "kHW_AppleM1Item"; the text report prints the localized chipset name.
   item=$name
   if [ "$mac_identity" = 1 ]; then
    case "$name" in
     'Intel UHD Graphics 630') item=kHW_IntelUHDGraphics630Item;;
     'AMD Radeon Pro 5500M') item=kHW_AMDRadeonPro5500MItem;;
    esac
   fi
   printf '    <key>_name</key><string>%s</string>\n' "$(printf '%s' "$item" | escape)"
   # Keep the old shim alias for existing consumers, alongside macOS sppci_bus.
   echo "    <key>spdisplays_bus</key><string>spdisplays_$bus</string>"
   gpu_fields | fields_xml
   if [ -n "$panels" ]; then
    echo '    <key>spdisplays_ndrvs</key><array>'
    printf '%s\n' "$panels" | while IFS='|' read -r sid connector width height main mirror internal sname hz; do
     echo '     <dict>'
     printf '      <key>_name</key><string>%s</string>\n' "$(printf '%s' "$sname" | escape)"
     echo "      <key>_spdisplays_displayID</key><string>$sid</string>"
     screen_fields | fields_xml
     echo '     </dict>'
    done
    echo '    </array>'
   fi
   echo '   </dict>'
  else
   printf '    %s:\n\n' "$name"
   gpu_fields | fields_text '      '
   if [ -n "$panels" ]; then
    echo '      Displays:'
    printf '%s\n' "$panels" | while IFS='|' read -r sid connector width height main mirror internal sname hz; do
     printf '        %s:\n' "$sname"
     screen_fields | fields_text '          '
    done
   fi
   echo
  fi
 done
}

load_platform() { # IOPlatformExpertDevice string properties, "key|value" per line
 # String values print as "value", NUL-terminated data as <"value">; other data is skipped.
 platform_properties=$(ioreg -rd1 -c IOPlatformExpertDevice 2>/dev/null |
  sed -n 's/^[ |]*"\([^"]*\)" = <\{0,1\}"\(.*\)">\{0,1\}$/\1|\2/p')
}
platform() {
 printf '%s\n' "$platform_properties" | awk -v key="$1" 'index($0, key "|") == 1 { print substr($0, length(key) + 2); exit }'
}

machine_name() { # model identifier -> marketing family, as in About This Mac
 case "$1" in
  MacBookPro*) echo 'MacBook Pro';; MacBookAir*) echo 'MacBook Air';; MacBook*) echo 'MacBook';;
  iMacPro*) echo 'iMac Pro';; iMac*) echo 'iMac';; Macmini*) echo 'Mac mini';; MacPro*) echo 'Mac Pro';;
  *) echo 'Mac';;
 esac
}

hardware() { # label|xml key|xml type|value for each known field
 load_platform
 model=$(platform model)
 cores=$(sysctl -n hw.physicalcpu 2>/dev/null)
 memory=$(sysctl -n hw.memsize 2>/dev/null | awk '$1 > 0 { printf "%d GB", $1 / 1073741824 + 0.5 }')
 speed=$(sysctl -n hw.cpufrequency 2>/dev/null | awk '$1 > 0 { printf "%.1f GHz", $1 / 1e9 }')
 l2=$(sysctl -n hw.l2cachesize 2>/dev/null | awk '$1 > 0 { printf "%d KB", $1 / 1024 }')
 l3=$(sysctl -n hw.l3cachesize 2>/dev/null | awk '$1 > 0 { printf "%d MB", $1 / 1048576 }')
 echo "Model Name|machine_name|string|${model:+$(machine_name "$model")}"
 echo "Model Identifier|machine_model|string|$model"
 echo "Processor Name|cpu_type|string|$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"
 echo "Processor Speed|current_processor_speed|string|$speed"
 echo "Number of Processors|packages|integer|$(sysctl -n hw.packages 2>/dev/null)"
 echo "Total Number of Cores|number_processors|integer|$cores"
 echo "L2 Cache (per Core)|l2_cache_core|string|$l2"
 echo "L3 Cache|l3_cache|string|$l3"
 echo "Memory|physical_memory|string|$memory"
 echo "Serial Number (system)|serial_number|string|$(platform IOPlatformSerialNumber)"
 echo "Hardware UUID|platform_UUID|string|$(platform IOPlatformUUID)"
 echo "Provisioning UDID|provisioning_UDID|string|$(platform provisioning_UDID)"
}

software() {
 name=$(sw_vers -productName 2>/dev/null); version=$(sw_vers -productVersion 2>/dev/null)
 build=$(sw_vers -buildVersion 2>/dev/null)
 echo "System Version|os_version|string|${version:+${name:-macOS} $version${build:+ ($build)}}"
 echo "Kernel Version|kernel_version|string|$(uname -sr 2>/dev/null)"
 echo "Boot Volume|boot_volume|string|Macintosh HD"
 echo "Boot Mode|boot_mode|string|normal_boot"
 echo "Computer Name|local_host_name|string|$(hostname -s 2>/dev/null)"
 echo "User Name|user_name|string|${USER:-$(id -un 2>/dev/null)}"
}

overview_xml() { # $1 = _name; fields on stdin; empty values are omitted
 echo '   <dict>'
 echo "    <key>_name</key><string>$1</string>"
 while IFS='|' read -r label key kind value; do
  [ -n "$value" ] || continue
  if [ "$kind" = integer ]; then
   case "$value" in *[!0-9]*) continue;; esac
   echo "    <key>$key</key><integer>$value</integer>"
  else
   echo "    <key>$key</key><string>$(printf '%s' "$value" | escape)</string>"
  fi
 done
 echo '   </dict>'
}

overview_text() { # $1 = section title, $2 = overview title; fields on stdin
 printf '%s:\n\n    %s:\n\n' "$1" "$2"
 while IFS='|' read -r label key kind value; do
  [ "$key" != boot_mode ] || value=Normal
  [ -z "$value" ] || printf '      %s: %s\n' "$label" "$value"
 done
 echo
}

hardware_nics() { # physical host interfaces in ifindex order
 for path in "$host"/sys/class/net/*; do
  [ -e "$path/device" ] || continue
  printf '%s %s\n' "$(cat "$path/ifindex" 2>/dev/null || echo 0)" "${path##*/}"
 done | sort -n | while read -r _ name; do echo "$name"; done
}

default_route_interface() { # the up IPv4 default route with the lowest metric
 awk 'NR > 1 && $2 == "00000000" && $8 == "00000000" && (best == "" || $7 + 0 < metric) { best = $1; metric = $7 + 0 }
  END { if (best != "") print best }' "$host/proc/net/route" 2>/dev/null
}

# The BSD names the guest's network stack gives these interfaces (xnu's route.c):
# en0 is the default-route interface when it is a physical NIC, else the first
# one; the other physical NICs follow as en1, en2, ... in ifindex order.
interfaces() { # $1 = wired|wireless; prints "<macOS BSD name> <Linux name>"
 nics=$(hardware_nics)
 default=$(default_route_interface)
 primary=
 for name in $nics; do [ "$name" = "$default" ] && primary=$name; done
 [ -n "$primary" ] || primary=$(printf '%s\n' "$nics" | sed -n 1p)
 next=1
 for name in $nics; do
  if [ "$name" = "$primary" ]; then bsd=en0; else bsd=en$next; next=$((next + 1)); fi
  path="$host/sys/class/net/$name"
  if [ -d "$path/wireless" ] || [ -e "$path/phy80211" ]; then kind=wireless; else kind=wired; fi
  [ "$kind" = "$1" ] && echo "$bsd $name"
 done
}

# The launcher's RCLOL_PLATFORM_PROFILE, else the installed profile.
platform_profile() {
 printf '%s\n' "${RCLOL_PLATFORM_PROFILE:-$(sed -n 's/^profile=//p' "${RCLOL_SYSTEM_PROP:-/private/etc/darling-system.prop}" 2>/dev/null | tail -n 1)}"
}

# The card type macOS prints with the Wi-Fi card's PCI vendor and device IDs:
# the MacBookPro16,1's Broadcom card in the compat profile, the host card with
# RCLOL_PLATFORM_PROFILE=host.
wifi_card_ids() { # $1 = Linux interface name
 if [ "$(platform_profile)" = host ]; then
  vendor=$(cat "$host/sys/class/net/$1/device/vendor" 2>/dev/null)
  device=$(cat "$host/sys/class/net/$1/device/device" 2>/dev/null)
  if [ -n "$vendor" ] && [ -n "$device" ]; then
   printf '(0x%X, 0x%X)' "$((vendor))" "$((device))"
   return
  fi
 fi
 printf '(0x14E4, 0x7BF)'
}

# The PulseAudio default sink or source as the host's pactl describes it:
# "description|vendor|bus|form factor", nothing when pactl or the server is missing.
pulse_default() { # $1 = sink|source
 pactl="$host/usr/bin/pactl"
 [ -x "$pactl" ] || pactl="$host/run/current-system/sw/bin/pactl"
 [ -x "$pactl" ] || return 0
 [ "$1" = sink ] && label=Sink || label=Source
 default=$(LC_ALL=C "$pactl" info 2>/dev/null | sed -n "s/^Default $label: //p" | head -n 1)
 [ -n "$default" ] || return 0
 LC_ALL=C "$pactl" list "${1}s" 2>/dev/null | awk -v kind="$label" -v want="$default" '
  function prop(line) { sub(/^[^=]*= "/, "", line); sub(/"$/, "", line); return line }
  index($0, kind " #") == 1 { if (found) exit; name = ""; next }
  /^\tName: / { name = substr($0, 8); found = (name == want); next }
  !found { next }
  /^\tDescription: / { description = substr($0, 15) }
  /^\t\tdevice\.vendor\.name = / { vendor = prop($0) }
  /^\t\tdevice\.bus = / { bus = prop($0) }
  /^\t\tdevice\.form_factor = / { form = prop($0) }
  END {
   if (!found) exit
   gsub(/[|]/, "", description); gsub(/[|]/, "", vendor)
   printf "%s|%s|%s|%s\n", description, vendor, bus, form
  }'
}

# CoreAudio's devices (patches/darling.patch, AudioHardwareImplPA.cpp): the
# PulseAudio default source and sink, presented as the MacBookPro16,1's built-in
# microphone and speakers in the compat profile, or with the default device's
# PulseAudio description, vendor and bus with RCLOL_PLATFORM_PROFILE=host
# ("PulseAudio" when the server does not describe it). Channels and sample rate
# are the 2 channels and 44100 Hz CoreAudio reports for both devices.
audio_devices() { # input|output, name, manufacturer, transport key, source name
 if [ "$(platform_profile)" = host ]; then
  for kind in input output; do
   [ "$kind" = input ] && pulse=$(pulse_default source) || pulse=$(pulse_default sink)
   IFS='|' read -r name maker bus form <<EOF
$pulse
EOF
   case "$bus" in
    usb) transport=usb;; bluetooth) transport=bluetooth;; firewire) transport=firewire;;
    *) if [ "$form" = internal ] || [ "$bus" = pci ] || [ "$bus" = isa ]; then transport=builtin; else transport=unknown; fi;;
   esac
   # The host devices have no data source, so macOS prints no Input/Output Source.
   echo "$kind|${name:-PulseAudio}|${maker:-PulseAudio}|$transport|"
  done
 else
  echo 'input|MacBook Pro Microphone|Apple Inc.|builtin|MacBook Pro Microphone'
  echo 'output|MacBook Pro Speakers|Apple Inc.|builtin|MacBook Pro Speakers'
 fi
}

transport_text() {
 case "$1" in
  builtin) echo Built-in;; usb) echo USB;; bluetooth) echo Bluetooth;; firewire) echo FireWire;; *) echo Unknown;;
 esac
}

audio_report() { # text|xml; macOS 15.5's layout, XML keys in its sorted order
 if [ "$1" = xml ]; then
  echo '   <dict>'
  echo '    <key>_items</key>'
  echo '    <array>'
 else
  printf 'Audio:\n\n    Devices:\n\n'
 fi
 audio_devices | while IFS='|' read -r kind name maker transport source; do
  if [ "$1" = xml ]; then
   echo '     <dict>'
   printf '      <key>_name</key><string>%s</string>\n' "$(printf '%s' "$name" | escape)"
   if [ "$kind" = input ]; then
    echo '      <key>coreaudio_default_audio_input_device</key><string>spaudio_yes</string>'
    echo '      <key>coreaudio_device_input</key><integer>2</integer>'
   else
    echo '      <key>_properties</key><string>coreaudio_default_audio_system_device</string>'
    echo '      <key>coreaudio_default_audio_output_device</key><string>spaudio_yes</string>'
    echo '      <key>coreaudio_default_audio_system_device</key><string>spaudio_yes</string>'
   fi
   printf '      <key>coreaudio_device_manufacturer</key><string>%s</string>\n' "$(printf '%s' "$maker" | escape)"
   [ "$kind" = input ] || echo '      <key>coreaudio_device_output</key><integer>2</integer>'
   echo '      <key>coreaudio_device_srate</key><real>44100</real>'
   echo "      <key>coreaudio_device_transport</key><string>coreaudio_device_type_$transport</string>"
   [ -z "$source" ] || printf '      <key>coreaudio_%s_source</key><string>%s</string>\n' "$kind" "$(printf '%s' "$source" | escape)"
   echo '     </dict>'
  else
   printf '        %s:\n\n' "$name"
   if [ "$kind" = input ]; then
    printf '          Default Input Device: Yes\n          Input Channels: 2\n'
    printf '          Manufacturer: %s\n' "$maker"
   else
    printf '          Default Output Device: Yes\n          Default System Output Device: Yes\n'
    printf '          Manufacturer: %s\n          Output Channels: 2\n' "$maker"
   fi
   printf '          Current SampleRate: 44100\n          Transport: %s\n' "$(transport_text "$transport")"
   if [ -n "$source" ]; then
    [ "$kind" = input ] && printf '          Input Source: %s\n' "$source" || printf '          Output Source: %s\n' "$source"
   fi
   echo
  fi
 done
 if [ "$1" = xml ]; then
  echo '    </array>'
  echo '    <key>_name</key><string>coreaudio_device</string>'
  echo '   </dict>'
 fi
}

storage_volumes() { # name|BSD name|mount point|writable, as an Intel T2 Mac on macOS 15.5 lists them
 # The volumes and their device names are the ones statfs and `mount` report for the
 # guest (the Data volume and the sealed system snapshot on /); see
 # docs/PLATFORM_IDENTITY.md.
 echo 'Macintosh HD - Data|disk1s1|/System/Volumes/Data|yes'
 echo 'Macintosh HD|disk1s5s1|/|no'
}

storage_sizes() { # mount point -> "capacity free" in bytes, from the real file system
 df -k -P "$1" 2>/dev/null | awk 'NR == 2 && $2 ~ /^[0-9]+$/ && $4 ~ /^[0-9]+$/ { printf "%.0f %.0f\n", $2 * 1024, $4 * 1024 }'
}

byte_text() { # bytes -> "245.11 GB (245,107,195,904 bytes)", in decimal units as macOS prints
 awk -v n="$1" 'BEGIN {
  unit = "bytes"; value = n
  if (n >= 1e12) { unit = "TB"; value = n / 1e12 } else if (n >= 1e9) { unit = "GB"; value = n / 1e9 }
  else if (n >= 1e6) { unit = "MB"; value = n / 1e6 } else if (n >= 1e3) { unit = "KB"; value = n / 1e3 }
  digits = sprintf("%.0f", n); grouped = ""
  while (length(digits) > 3) { grouped = "," substr(digits, length(digits) - 2) grouped; digits = substr(digits, 1, length(digits) - 3) }
  grouped = digits grouped
  if (unit == "bytes") printf "%s bytes\n", grouped
  else printf "%.2f %s (%s bytes)\n", value, unit, grouped
 }'
}

storage_report() { # text|xml; macOS 15.5's layout, XML keys in its sorted order
 # Sizes and free space are the guest file system's own. The internal SSD's model
 # (Device Name) and the volume UUIDs are left out: there is no source for them.
 storage_volumes | while IFS='|' read -r name bsd mount writable; do
  sizes=$(storage_sizes "$mount")
  [ -n "$sizes" ] || continue
  capacity=${sizes% *}; free=${sizes#* }
  if [ "$1" = xml ]; then
   echo '   <dict>'
   echo "    <key>_name</key><string>$name</string>"
   echo "    <key>bsd_name</key><string>$bsd</string>"
   echo '    <key>file_system</key><string>APFS</string>'
   echo "    <key>free_space_in_bytes</key><integer>$free</integer>"
   echo '    <key>ignore_ownership</key><string>no</string>'
   echo "    <key>mount_point</key><string>$mount</string>"
   echo '    <key>physical_drive</key>'
   echo '    <dict>'
   echo '     <key>is_internal_disk</key><string>yes</string>'
   echo '     <key>media_name</key><string>AppleAPFSMedia</string>'
   echo '     <key>medium_type</key><string>ssd</string>'
   echo '     <key>partition_map_type</key><string>unknown_partition_map_type</string>'
   echo '     <key>protocol</key><string>PCI-Express</string>'
   echo '     <key>smart_status</key><string>Verified</string>'
   echo '    </dict>'
   echo "    <key>size_in_bytes</key><integer>$capacity</integer>"
   echo "    <key>writable</key><string>$writable</string>"
   echo '   </dict>'
  else
   printf '    %s:\n\n' "$name"
   printf '      Free: %s\n' "$(byte_text "$free")"
   printf '      Capacity: %s\n' "$(byte_text "$capacity")"
   printf '      Mount Point: %s\n' "$mount"
   printf '      File System: APFS\n'
   [ "$writable" = yes ] && printf '      Writable: Yes\n' || printf '      Writable: No\n'
   printf '      Ignore Ownership: No\n'
   printf '      BSD Name: %s\n' "$bsd"
   printf '      Physical Drive:\n'
   printf '          Media Name: AppleAPFSMedia\n'
   printf '          Medium Type: SSD\n'
   printf '          Protocol: PCI-Express\n'
   printf '          Internal: Yes\n'
   printf '          Partition Map Type: Unknown\n'
   printf '          S.M.A.R.T. Status: Verified\n\n'
  fi
 done
}

xml_report() {
 echo '<?xml version="1.0" encoding="UTF-8"?>'
 echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
 echo '<plist version="1.0">'
 echo '<array>'
 for type in $types; do
  echo ' <dict>'
  echo "  <key>_dataType</key><string>$type</string>"
  echo '  <key>_items</key>'
  echo '  <array>'
  case "$type" in
   SPHardwareDataType) hardware | overview_xml hardware_overview;;
   SPSoftwareDataType) software | overview_xml os_overview;;
   SPDisplaysDataType) display_report xml;;
   SPAudioDataType) audio_report xml;;
   SPStorageDataType) storage_report xml;;
   SPEthernetDataType)
    interfaces wired | while read -r name _; do
     echo '   <dict>'
     echo '    <key>_name</key><string>ethernet</string>'
     echo "    <key>spethernet_BSD_Name</key><string>$name</string>"
     echo '   </dict>'
    done;;
   SPAirPortDataType)
    echo '   <dict>'
    echo '    <key>spairport_airport_interfaces</key>'
    echo '    <array>'
    interfaces wireless | while read -r name linux; do
     echo '     <dict>'
     echo "      <key>_name</key><string>$name</string>"
     echo "      <key>spairport_wireless_card_type</key><string>spairport_wireless_card_type_wifi $(wifi_card_ids "$linux")</string>"
     echo '     </dict>'
    done
    echo '    </array>'
    echo '   </dict>';;
  esac
  echo '  </array>'
  echo ' </dict>'
 done
 echo '</array>'
 echo '</plist>'
}

# -json prints the same report the way macOS 10.15+ does (NSJSONSerialization's
# pretty printing): one object keyed by data type, each holding that type's _items,
# every dictionary's keys in byte order, two-space indents, " : " separators, an
# empty array as "[", a blank line and "]", unescaped slashes and no final newline.
# This reads only the plist subset xml_report writes (dict, array, key, string,
# integer, real) and runs under the guest's one-true-awk.
plist_json() {
 LC_ALL=C awk '
  function unxml(s) { gsub(/&lt;/, "<", s); gsub(/&gt;/, ">", s); gsub(/&amp;/, "\\&", s); return s }
  function jstr(s,   out, c, i) { # gsub backslash rules differ between awks; escape by hand
   out = ""
   for (i = 1; i <= length(s); i++) {
    c = substr(s, i, 1)
    if (c == "\\" || c == "\"") out = out "\\" c
    else if (c == "\t") out = out "\\t"
    else out = out c
   }
   return "\"" out "\""
  }
  function pad(n,   out) { out = ""; while (n-- > 0) out = out " "; return out }
  function node(kind, value) {
   count++; kind_of[count] = kind; value_of[count] = value; kids[count] = 0
   if (depth > 0) {
    parent = stack[depth]; kids[parent]++
    child[parent, kids[parent]] = count; name_of[parent, kids[parent]] = pending
   } else if (!root) root = count
   pending = ""
   return count
  }
  function order(n,   i, j, swap) { # ranks node n children by key; arrays keep their order
   for (i = 1; i <= kids[n]; i++) rank[n, i] = i
   if (kind_of[n] != "dict") return
   for (i = 2; i <= kids[n]; i++)
    for (j = i; j > 1 && name_of[n, rank[n, j]] "" < name_of[n, rank[n, j - 1]] ""; j--) {
     swap = rank[n, j]; rank[n, j] = rank[n, j - 1]; rank[n, j - 1] = swap
    }
  }
  function emit(n, indent,   i, last) {
   if (kind_of[n] == "string") { printf "%s", jstr(value_of[n]); return }
   if (kind_of[n] == "number") { printf "%s", value_of[n]; return }
   last = (kind_of[n] == "dict") ? "}" : "]"
   printf "%s\n", (kind_of[n] == "dict") ? "{" : "["
   if (kids[n] == 0) { printf "\n%s%s", pad(indent), last; return }
   order(n)
   for (i = 1; i <= kids[n]; i++) {
    printf "%s", pad(indent + 2)
    if (kind_of[n] == "dict") printf "%s : ", jstr(name_of[n, rank[n, i]])
    emit(child[n, rank[n, i]], indent + 2)
    printf "%s\n", (i < kids[n]) ? "," : ""
   }
   printf "%s%s", pad(indent), last
  }
  { text = text $0 "\n" }
  END {
   while (match(text, /<[^>]*>/)) {
    between = substr(text, 1, RSTART - 1); tag = substr(text, RSTART, RLENGTH)
    text = substr(text, RSTART + RLENGTH)
    if (tag == "<dict>" || tag == "<array>") { n = node(substr(tag, 2, length(tag) - 2), ""); stack[++depth] = n }
    else if (tag == "</dict>" || tag == "</array>") depth--
    else if (tag == "</key>") pending = unxml(between)
    else if (tag == "</string>") node("string", unxml(between))
    else if (tag == "</integer>" || tag == "</real>") node("number", between + 0)
   }
   # The top level is an object keyed by data type, sorted, each holding its _items.
   types = 0
   for (i = 1; i <= kids[root]; i++) {
    report = child[root, i]; type = ""; items = 0
    for (j = 1; j <= kids[report]; j++) {
     if (name_of[report, j] == "_dataType") type = value_of[child[report, j]]
     if (name_of[report, j] == "_items") items = child[report, j]
    }
    if (type == "" || !items || (type in seen)) continue
    seen[type] = 1; types++; type_name[types] = type; type_items[types] = items
   }
   for (i = 2; i <= types; i++)
    for (j = i; j > 1 && type_name[j] "" < type_name[j - 1] ""; j--) {
     swap = type_name[j]; type_name[j] = type_name[j - 1]; type_name[j - 1] = swap
     swap = type_items[j]; type_items[j] = type_items[j - 1]; type_items[j - 1] = swap
    }
   printf "{\n"
   for (i = 1; i <= types; i++) {
    printf "  %s : ", jstr(type_name[i]); emit(type_items[i], 2)
    printf "%s\n", (i < types) ? "," : ""
   }
   printf "}"
  }'
}

# -xml wins over -json, in either order, as on macOS.
if [ "$xml" = 1 ]; then
 xml_report
 exit 0
fi
if [ "$json" = 1 ]; then
 xml_report | plist_json
 exit 0
fi

for type in $types; do
 case "$type" in
  SPHardwareDataType) hardware | overview_text Hardware 'Hardware Overview';;
  SPSoftwareDataType) software | overview_text Software 'System Software Overview';;
  SPDisplaysDataType)
   printf 'Graphics/Displays:\n\n'
   display_report text;;
  SPAudioDataType) audio_report text;;
  SPStorageDataType)
   printf 'Storage:\n\n'
   storage_report text;;
  SPEthernetDataType)
   printf 'Ethernet Cards:\n\n'
   interfaces wired | while read -r name _; do
    printf '    ethernet:\n\n      Type: Ethernet Controller\n      BSD name: %s\n\n' "$name"
   done;;
  SPAirPortDataType)
   printf 'Wi-Fi:\n\n      Interfaces:\n'
   interfaces wireless | while read -r name linux; do
    printf '        %s:\n          Card Type: Wi-Fi  %s\n\n' "$name" "$(wifi_card_ids "$linux")"
   done;;
 esac
done
