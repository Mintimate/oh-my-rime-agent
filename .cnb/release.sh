#!/bin/sh
set -eu
version=${CNB_BRANCH#v}
if ! printf '%s\n' "$version" | grep -Eq '^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-rc\.[0-9]+)?$'; then
  echo 'Expected vX.Y.Z or vX.Y.Z-rc.N' >&2
  exit 1
fi
repo="$CNB_DOCKER_REGISTRY/$CNB_REPO_SLUG_LOWERCASE"
image="$repo:$version"
docker build --platform linux/amd64 --build-arg VERSION="$version" --build-arg REVISION="$CNB_COMMIT" -t "$image" .
# Verify the final non-root image without any real secrets or network access.
cid=$(docker run -d --network none -e AI_GATEWAY_API_KEY=offline -e AI_GATEWAY_MODEL=offline \
  -e AI_GATEWAY_BASE_URL=https://offline.invalid/v1 -e CNB_KNOWLEDGE_BASE_TOKEN=offline \
  -e SANDBOX_BASE_URL=http://offline.invalid -e SANDBOX_API_KEY=offline "$image")
trap 'docker rm -f "$cid" >/dev/null' EXIT
attempt=0
until docker exec "$cid" node -e 'fetch("http://127.0.0.1:9001/health").then(async r=>{if(!r.ok || (await r.json()).version!==process.env.APP_VERSION)process.exit(1)}).catch(()=>process.exit(1))'; do
  attempt=$((attempt+1))
  if [ "$attempt" -ge 20 ]; then docker logs "$cid"; exit 1; fi
  sleep 1
done
docker push "$image"
docker tag "$image" "$repo:sha-$CNB_COMMIT"
docker push "$repo:sha-$CNB_COMMIT"
case "$version" in
  *-rc.*) echo 'RC published without production promotion' ;;
  *) docker tag "$image" "$repo:latest"; docker push "$repo:latest" ;;
esac
