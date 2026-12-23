#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Build startstop_off.jar (Java 8 / classfile 52.0) for VW MIB3 LG (MOI3).
# Uses Docker amazoncorretto:8-alpine-jdk by default; set USE_LOCAL_JDK=1 to use
# a locally installed JDK 8 (javac + jar).
set -eu

DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"

if [ "${USE_LOCAL_JDK:-0}" = "1" ]; then
    rm -rf "$DIR/build"
    mkdir -p "$DIR/build"
    javac -source 8 -target 8 -Xlint:unchecked -d "$DIR/build" "$DIR/moi3startstop/Agent.java"
    jar cfm "$DIR/startstop_off.jar" "$DIR/MANIFEST.MF" -C "$DIR/build" .
    rm -rf "$DIR/build"
else
    docker run --rm -v "$DIR:/work" amazoncorretto:8-alpine-jdk sh -c '
        set -eu
        rm -rf /work/build
        mkdir -p /work/build
        javac -source 8 -target 8 -Xlint:unchecked -d /work/build /work/moi3startstop/Agent.java
        jar cfm /work/startstop_off.jar /work/MANIFEST.MF -C /work/build .
        rm -rf /work/build
    '
fi

echo "Built: $DIR/startstop_off.jar"
