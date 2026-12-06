# Harbor CLI in a Linux container that drives the host's Docker daemon (socket-mounted).
# Used on Windows, where the native Harbor CLI is unreliable; see harbor.runner in the profile.
FROM docker:29-cli AS dockercli
FROM python:3.12-slim
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
RUN pip install --no-cache-dir "harbor==0.25.0" && harbor --version
ENTRYPOINT ["harbor"]
