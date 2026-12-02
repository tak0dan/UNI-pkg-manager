#!/bin/sh
# Read-only metadata from throwaway containers (host network). Output only through stdout: no root-owned files.
. ./data/names.env
OUT=./data/ctr2
APTN="$APTN zoom"; DNFN="$DNFN zoom"; ZYPPERN="$ZYPPERN zoom"
for img in debian:trixie ubuntu:24.04; do
  tag=$(echo $img | tr ':.' '__')
  timeout 500 docker run --rm --network host --memory 1g -e NAMES="$APTN" $img sh -c '
    apt-get update -qq >/dev/null 2>&1
    for n in $NAMES; do echo "@@ $n"; apt-cache show --no-all-versions $n 2>/dev/null | grep -E "^(Package|Version|Homepage|Description[^:]*):"; done' > $OUT/apt_$tag.txt
done
timeout 600 docker run --rm --network host --memory 1g -e NAMES="$DNFN" fedora:43 sh -c \
  'dnf -q repoquery --latest-limit 1 --qf "%{name}\t%{version}-%{release}\t%{url}\t%{summary}\n" $NAMES 2>/dev/null' > $OUT/dnf.txt
timeout 600 docker run --rm --network host --memory 1g -e NAMES="$ZYPPERN" opensuse/tumbleweed sh -c '
  zypper -n -q refresh >/dev/null 2>&1
  for n in $NAMES; do echo "@@ $n"; LC_ALL=C zypper -n info $n 2>/dev/null | grep -E "^(Name|Version|Upstream URL|Summary) *:"; done' > $OUT/zypper.txt
echo done > $OUT/DONE
