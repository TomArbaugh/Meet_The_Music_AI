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
SIZE="${PHOENIX_SIZE:-small_3_0}"   # 2 GB: the demo and two private copies. medium_3_0 (4 GB) has room for about six (COPIES and mem_limit in compose.yaml)
NAME="${PHOENIX_NAME:-phoenix-2gb}"
ADDRESS_NAME="phoenix-address"      # the fixed address. It moves to a new server only once that one works
PREFIX="${SECRETS_PREFIX:-/meetthemusic}"
HERE="$(cd "$(dirname "$0")" && pwd)"
ls_aws() { aws lightsail "$@" --region "$REGION"; }

WORK="$(mktemp -d)"; chmod 700 "$WORK"
trap 'rm -rf -- "$WORK"' EXIT
umask 077

if ! ls_aws get-instance --instance-name "$NAME" >/dev/null 2>&1; then
  PRICE="$(ls_aws get-bundles --query "bundles[?bundleId=='$SIZE'].price | [0]" --output text)"
  echo "This will make a Lightsail server called '$NAME' ($SIZE) in $REGION: \$$PRICE a month until you delete it."
  read -r -p "Continue? [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || { echo "Cancelled."; exit 1; }
  ls_aws create-instances --instance-names "$NAME" --availability-zone "${REGION}a" --blueprint-id ubuntu_24_04 --bundle-id "$SIZE" >/dev/null
fi
echo "Waiting for the server..."
for _ in $(seq 60); do
  [[ "$(ls_aws get-instance-state --instance-name "$NAME" --query state.name --output text)" == "running" ]] && break
  sleep 5
done

ls_aws get-static-ip --static-ip-name "$ADDRESS_NAME" >/dev/null 2>&1 || ls_aws allocate-static-ip --static-ip-name "$ADDRESS_NAME" >/dev/null
ADDRESS="$(ls_aws get-static-ip --static-ip-name "$ADDRESS_NAME" --query staticIp.ipAddress --output text)"

# The web is open to everyone (it is a public demo); ssh only to where you are now, and to Lightsail's own console.
ME="$(curl -fsS -4 https://checkip.amazonaws.com)"
[[ "$ME" =~ ^[0-9.]+$ ]] || { echo "Couldn't find this computer's address."; exit 1; }
ls_aws put-instance-public-ports --instance-name "$NAME" --port-infos \
  "[{\"fromPort\":80,\"toPort\":80,\"protocol\":\"tcp\"},{\"fromPort\":443,\"toPort\":443,\"protocol\":\"tcp\"},{\"fromPort\":8443,\"toPort\":8443,\"protocol\":\"tcp\"},{\"fromPort\":22,\"toPort\":22,\"protocol\":\"tcp\",\"cidrs\":[\"$ME/32\"],\"cidrListAliases\":[\"lightsail-connect\"]}]" >/dev/null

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

# What lets Meet the Music ask for private copies. Made once, kept encrypted beside the site's signing secret, and read by the site itself.
key() { aws ssm get-parameter --region "$REGION" --name "$PREFIX/phoenix-key" --with-decryption --query Parameter.Value --output text 2>/dev/null; }
if ! key > "$WORK/key-value"; then
  printf %s "$(openssl rand -hex 32)" > "$WORK/key-value"
  aws ssm put-parameter --region "$REGION" --name "$PREFIX/phoenix-key" --type SecureString --value "file://$WORK/key-value" >/dev/null
  echo "Created encrypted secret $PREFIX/phoenix-key."
fi
printf 'PHOENIX_DOMAIN=%s\nKEEPER_KEY=%s\n' "$DOMAIN" "$(tr -d '\n' < "$WORK/key-value")" > "$WORK/env"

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
for _ in $(seq 24); do   # a new server needs a minute before it can say what its own keys are
  ls_aws get-instance-access-details --instance-name "$NAME" --protocol ssh --output json > "$WORK/access.json"
  python3 -c 'import json,sys; sys.exit(not json.load(open(sys.argv[1]))["accessDetails"].get("hostKeys"))' "$WORK/access.json" && break
  sleep 5
done
SERVER="$(ls_aws get-instance --instance-name "$NAME" --query instance.publicIpAddress --output text)"   # its own address until the fixed one moves to it
python3 - "$WORK" <<'PY'
import json, pathlib, sys
work = pathlib.Path(sys.argv[1])
d = json.loads((work / "access.json").read_text())["accessDetails"]
(work / "key").write_text(d["privateKey"].rstrip("\n") + "\n")
(work / "key-cert.pub").write_text(d["certKey"].rstrip("\n") + "\n")
(work / "known").write_text("".join(f"phoenix {k['algorithm']} {k['publicKey']}\n" for k in d["hostKeys"]))
(work / "user").write_text(d["username"])
PY
SSH=(-i "$WORK/key" -o "CertificateFile=$WORK/key-cert.pub" -o "UserKnownHostsFile=$WORK/known" -o HostKeyAlias=phoenix -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o ConnectTimeout=15)
HOST="$(cat "$WORK/user")@$SERVER"

for _ in $(seq 24); do ssh "${SSH[@]}" "$HOST" true 2>/dev/null && break; sleep 5; done   # a new server takes a while to accept the key. If it never does, restart it in Lightsail and run this again
ssh "${SSH[@]}" "$HOST" 'mkdir -p -m 700 ~/new'
scp -qr "${SSH[@]}" "$HERE"/private "$HERE"/{compose.yaml,Caddyfile,Dockerfile,add_button.py,button.html,on_server.sh} "$WORK/env" "$WORK/demo.db" "$HOST:new/"
ssh "${SSH[@]}" "$HOST" 'sudo bash ~/new/on_server.sh ~/new; status=$?; rm -rf ~/new; exit $status'

# The fixed address moves over once everything is installed. The old server, if there is one, is left as it is.
HOLDS="$(ls_aws get-static-ip --static-ip-name "$ADDRESS_NAME" --query staticIp.attachedTo --output text)"
if [[ "$HOLDS" != "$NAME" ]]; then
  [[ "$HOLDS" == "None" ]] || ls_aws detach-static-ip --static-ip-name "$ADDRESS_NAME" >/dev/null
  ls_aws attach-static-ip --static-ip-name "$ADDRESS_NAME" --instance-name "$NAME" >/dev/null
  HOST="$(cat "$WORK/user")@$ADDRESS"
  for _ in $(seq 12); do   # the certificate can be had only now that the domain leads here
    sleep 5
    ssh "${SSH[@]}" "$HOST" 'cd /opt/phoenix 2>/dev/null || true; sudo docker compose --project-directory /opt/phoenix restart caddy' >/dev/null 2>&1 && break
  done
fi

echo "Waiting for https://$DOMAIN ..."
for _ in $(seq 60); do curl -fsS -o /dev/null "https://$DOMAIN/healthz" 2>/dev/null && break; sleep 3; done
curl -fsS -o /dev/null "https://$DOMAIN/healthz"
for _ in $(seq 40); do curl -fsS -o /dev/null "https://$DOMAIN:8443/healthz" 2>/dev/null && break; sleep 3; done
curl -fsS -o /dev/null "https://$DOMAIN:8443/healthz"

echo
echo "The demo is running at https://$DOMAIN"
echo "To have the live site link to it: OBSERVABILITY_URL=https://$DOMAIN deploy/deploy.sh <alert-email>"
echo "For private copies: PRIVATE_PHOENIX_URL=https://$DOMAIN:8443 deploy/deploy.sh <alert-email>"
[[ "$HOLDS" == "$NAME" || "$HOLDS" == "None" ]] || echo "The old server '$HOLDS' is still running and still costs money. Delete it in Lightsail when you are happy with this one."
