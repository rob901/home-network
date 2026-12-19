#!/usr/bin/env bash
# Makes the release signing key for the Homenet Android app, once, outside the
# (public) repo:
#   ~/.config/home-network/android-release.jks
#   ~/.config/home-network/android-signing.properties   (its password)
# Both go into `make backup`. Keep them: an app signed with a different key
# can't be installed over this one (it would have to be uninstalled first).
set -euo pipefail

CONF=$(dirname "${HOMENET_SECRETS:-$HOME/.config/home-network/secrets.sops.yaml}")
KS="$CONF/android-release.jks"
PROPS="$CONF/android-signing.properties"
JAVA_HOME=${ANDROID_JAVA:-"/Applications/Android Studio.app/Contents/jbr/Contents/Home"}

if [ -e "$KS" ]; then
  echo "Signing key already exists: $KS"
  exit 0
fi

umask 077
HOMENET_KS_PW=$(openssl rand -base64 33 | tr -d '/+=' | cut -c1-32)
export HOMENET_KS_PW
"$JAVA_HOME/bin/keytool" -genkeypair -keystore "$KS" -storetype PKCS12 \
  -alias homenet -keyalg RSA -keysize 4096 -validity 10000 \
  -dname "CN=Homenet" \
  -storepass:env HOMENET_KS_PW -keypass:env HOMENET_KS_PW >/dev/null

cat > "$PROPS" <<EOF
storeFile=$KS
storePassword=$HOMENET_KS_PW
keyAlias=homenet
keyPassword=$HOMENET_KS_PW
EOF
echo "Made the Android signing key: $KS"
echo "Run 'make backup' so it is in your offline backup."
