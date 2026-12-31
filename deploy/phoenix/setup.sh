#!/usr/bin/env bash
# Make (or update) the small server with the public Phoenix demo: chats we picked, that anyone can look at and nobody can change.
# You run this; the server costs money.
#
#   deploy/phoenix/record.sh                              first: chat, and delete the chats you don't want (http://localhost:6006)
#   deploy/phoenix/setup.sh phoenix.meetthemusic.live     then: publish the rest. It lists them and asks before anything is sent
#
# Until the domain points at the server, it stops and says what to put in the DNS. Running it again is safe, and replaces the demo's chats
# with the ones you have now. Needs: AWS credentials (`aws login`), Docker, python3, ssh.
set -euo pipefail

DOMAIN="${1:?usage: deploy/phoenix/setup.sh <domain, such as phoenix.meetthemusic.live>}"
[[ "$DOMAIN" =~ ^[a-z0-9-]+(\.[a-z0-9-]+)+$ ]] || { echo "That isn't a domain name: $DOMAIN"; exit 1; }
REGION="${APP_REGION:-us-east-2}"
SIZE="${PHOENIX_SIZE:-micro_3_0}"   # 1 GB. small_3_0 is 2 GB
NAME="phoenix"
HERE="$(cd "$(dirname "$0")" && pwd)"
ls_aws() { aws lightsail "$@" --region "$REGION"; }

WORK="$(mktemp -d)"; chmod 700 "$WORK"
trap 'rm -rf -- "$WORK"' EXIT
umask 077

if ! ls_aws get-instance --instance-name "$NAME" >/dev/null 2>&1; then
  PRICE="$(ls_aws get-bundles --query "bundles[?bundleId=='$SIZE'].price | [0]" --output text)"
  echo "This will make a Lightsail server called '$NAME' ($SIZE) with a fixed address, in $REGION: \$$PRICE a month until you delete it."
  read -r -p "Continue? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled."; exit 1; }
  ls_aws create-instances --instance-names "$NAME" --availability-zone "${REGION}a" --blueprint-id ubuntu_24_04 --bundle-id "$SIZE" >/dev/null
fi
echo "Waiting for the server..."
for _ in $(seq 60); do
  [[ "$(ls_aws get-instance-state --instance-name "$NAME" --query state.name --output text)" == "running" ]] && break
  sleep 5
done

ls_aws get-static-ip --static-ip-name "$NAME-address" >/dev/null 2>&1 || ls_aws allocate-static-ip --static-ip-name "$NAME-address" >/dev/null
[[ "$(ls_aws get-static-ip --static-ip-name "$NAME-address" --query staticIp.isAttached --output text)" == "True" ]] \
  || ls_aws attach-static-ip --static-ip-name "$NAME-address" --instance-name "$NAME" >/dev/null
ADDRESS="$(ls_aws get-static-ip --static-ip-name "$NAME-address" --query staticIp.ipAddress --output text)"

# The web is open to everyone (it is a public demo); ssh only to where you are now, and to Lightsail's own console.
ME="$(curl -fsS -4 https://checkip.amazonaws.com)"
[[ "$ME" =~ ^[0-9.]+$ ]] || { echo "Couldn't find this computer's address."; exit 1; }
ls_aws put-instance-public-ports --instance-name "$NAME" --port-infos \
  "[{\"fromPort\":80,\"toPort\":80,\"protocol\":\"tcp\"},{\"fromPort\":443,\"toPort\":443,\"protocol\":\"tcp\"},{\"fromPort\":22,\"toPort\":22,\"protocol\":\"tcp\",\"cidrs\":[\"$ME/32\"],\"cidrListAliases\":[\"lightsail-connect\"]}]" >/dev/null

FOUND="$(python3 -c 'import socket,sys
try: print(socket.gethostbyname(sys.argv[1]))
except OSError: print("nothing yet")' "$DOMAIN")"
if [[ "$FOUND" != "$ADDRESS" ]]; then
  echo
  echo "The server is ready. Now, where $DOMAIN's DNS is kept, add:"
  echo "  type A, name $DOMAIN, value $ADDRESS      (it points to: $FOUND)"
  echo "Then run this again. A new record can take a few minutes to be seen."
  exit 0
fi

echo "PHOENIX_DOMAIN=$DOMAIN" > "$WORK/env"

# The chats to publish: a copy of what record.sh has, without anything that was deleted.
DOCKER_HOST="${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}"
export DOCKER_HOST DOCKER_CONFIG="$WORK/docker"   # not ~/.docker: it may name a password helper that isn't installed, and these images are public
IMAGE="$(sed -n 's/^FROM //p' "$HERE/Dockerfile")"
docker run --rm -i --network none -v phoenix_recorder:/data --entrypoint /usr/bin/python3.13 "$IMAGE" - < "$HERE/pick_up.py" > "$WORK/demo.db"
echo
echo "Everyone will be able to read these, with the full prompts the app sent to Claude."
read -r -p "Publish them at https://$DOMAIN? [y/N] " answer
[[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled. Nothing was sent."; exit 1; }

# A sign-in to the server that AWS makes for a few minutes, with the server's own keys so we know it is ours.
ls_aws get-instance-access-details --instance-name "$NAME" --protocol ssh --output json > "$WORK/access.json"
python3 - "$WORK" "$ADDRESS" <<'PY'
import json, pathlib, sys
work, address = pathlib.Path(sys.argv[1]), sys.argv[2]
d = json.loads((work / "access.json").read_text())["accessDetails"]
(work / "key").write_text(d["privateKey"].rstrip("\n") + "\n")
(work / "key-cert.pub").write_text(d["certKey"].rstrip("\n") + "\n")
(work / "known").write_text("".join(f"{address} {k['algorithm']} {k['publicKey']}\n" for k in d["hostKeys"]))
(work / "user").write_text(d["username"])
PY
SSH=(-i "$WORK/key" -o "CertificateFile=$WORK/key-cert.pub" -o "UserKnownHostsFile=$WORK/known" -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=15)
HOST="$(cat "$WORK/user")@$ADDRESS"

ssh "${SSH[@]}" "$HOST" 'mkdir -p -m 700 ~/new'
scp -q "${SSH[@]}" "$HERE"/{compose.yaml,Caddyfile,Dockerfile,add_button.py,button.html,on_server.sh} "$WORK/env" "$WORK/demo.db" "$HOST:new/"
ssh "${SSH[@]}" "$HOST" 'sudo bash ~/new/on_server.sh ~/new; status=$?; rm -rf ~/new; exit $status'

echo "Waiting for https://$DOMAIN ..."
for _ in $(seq 60); do curl -fsS -o /dev/null "https://$DOMAIN/healthz" 2>/dev/null && break; sleep 3; done
curl -fsS -o /dev/null "https://$DOMAIN/healthz"

echo
echo "The demo is running at https://$DOMAIN"
echo "To have the live site link to it: OBSERVABILITY_URL=https://$DOMAIN deploy/deploy.sh <alert-email>"
