# Run the SDK on the builder architecture and publish for the target architecture.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0-noble@sha256:cf3f65c82e25016f002204a1940137934f5a368b4fa7084b6b744b08a4832eff AS build
ARG TARGETARCH

WORKDIR /source
COPY Worker.csproj packages.lock.json ./
RUN dotnet restore --locked-mode -p:UseAppHost=false

COPY Program.cs ./
RUN dotnet publish -c Release -o /app -a "$TARGETARCH" --self-contained false --no-restore -p:UseAppHost=false

FROM mcr.microsoft.com/dotnet/runtime:10.0-noble-chiseled-extra@sha256:0e1af2ea6f4cbf944d533e6bb6bb2dba1be932464d743b1abe7d450ac35749bb
WORKDIR /app
COPY --from=build /app/ ./
USER $APP_UID
ENTRYPOINT ["dotnet", "Worker.dll"]
