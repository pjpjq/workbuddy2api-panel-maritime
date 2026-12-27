# syntax=docker/dockerfile:1
# 面板前端：产物是纯静态文件、与目标平台无关，固定在构建机原生平台上构建
#（若以后要构建其他架构的镜像，Node 这一步也不必在模拟器里跑）。npm run build 含类型检查、ESLint 与单元测试。
FROM --platform=$BUILDPLATFORM node:24-alpine AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM --platform=$BUILDPLATFORM golang:1.26-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
COPY third_party/req/ third_party/req/
RUN go mod download
COPY . .
# 前端产物放进 go:embed 目录（构建上下文里的 internal/panel/dist 已被 .dockerignore 排除）
COPY --from=web /src/internal/panel/dist/ internal/panel/dist/
# 脚本去 CRLF（Windows 检出可能性）与权限在构建机原生平台完成，避免最终运行层额外起一次 QEMU RUN
RUN mkdir -p /out \
 && cp login.sh signin.sh credit.sh /out/ \
 && sed -i 's/\r$//' /out/login.sh /out/signin.sh /out/credit.sh \
 && chmod 755 /out/login.sh /out/signin.sh /out/credit.sh
# TARGETOS / TARGETARCH 放在公共拷贝之后，让双架构共享前面的依赖与源码缓存层
ARG TARGETOS
ARG TARGETARCH
# 一次编译全部二进制（工具进镜像，容器内可直接跑脚本）。全部纯 Go 原生交叉编译、-trimpath -s -w。
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go build -trimpath -ldflags="-s -w" -o /out/wb2api ./cmd/server \
 && CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go build -trimpath -ldflags="-s -w" -o /out/signin_bin ./cmd/signin \
 && CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go build -trimpath -ldflags="-s -w" -o /out/login ./cmd/login \
 && CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} go build -trimpath -ldflags="-s -w" -o /out/credit ./cmd/credit

FROM alpine:3.20
# python3：login.sh 的 JSON 解析 / 签到 / 落盘；bash：shell 脚本体。
RUN apk add --no-cache wget ca-certificates tzdata python3 bash gcompat libstdc++ proxychains-ng \
 && adduser -D -u 10001 app \
 && mkdir -p /app/auths /app/data \
 && ln -s /app/data/qoder-umid/sdk /home/app/.config \
 && ln -s /app/data/qoder-umid/sdk /.config \
 && ln -s /app/data/qoder-umid/sdk /root/.config \
 && chown -R app:app /app
WORKDIR /app
COPY --from=build /out/wb2api /app/wb2api
COPY --from=build /out/signin_bin /app/signin_bin
COPY --from=build /out/login /app/login
COPY --from=build /out/credit /app/credit
COPY --from=build /out/login.sh /out/signin.sh /out/credit.sh /app/
COPY scripts/probe_active.py /app/scripts/probe_active.py
# 许可证随程序一起分发（AGPL-3.0 与附加条款）
COPY LICENSE NOTICE /app/
COPY internal/providers/NOTICE /app/internal/providers/NOTICE
COPY internal/providers/cosy/NOTICE /app/internal/providers/cosy/NOTICE
# Maritime 运行时以 root 启动，初始化持久卷后降权到 app；/data 是平台持久卷。
RUN apk add --no-cache su-exec
COPY config.maritime.json /app/config.maritime.json
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod 755 /app/entrypoint.sh
EXPOSE 18789
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s \
  CMD wget -qO- http://127.0.0.1:18789/healthz || exit 1
# Maritime 适配：配置、账号与运行数据都落在 /data，重建容器不丢。
ENTRYPOINT ["/app/entrypoint.sh"]
