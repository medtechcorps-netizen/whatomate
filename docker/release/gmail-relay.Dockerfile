FROM --platform=linux/amd64 docker.io/library/golang:1.26.12-alpine@sha256:e48d0fb2a2d1aa6959b08cc4424ac6ec0f166af3812b6beec13b56dfc401c674 AS builder

ARG TARGETOS=linux
ARG TARGETARCH=amd64
ENV GOPROXY=https://proxy.golang.org
ENV GOSUMDB=sum.golang.org
ENV GOTOOLCHAIN=local
WORKDIR /src
RUN test "${TARGETOS}" = linux && test "${TARGETARCH}" = amd64
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -tags timetzdata \
      -trimpath -ldflags="-s -w" -o /out/gmail-relay ./cmd/gmail-relay \
    && printf 'relay:x:65532:65532:ReReply relay:/app:/sbin/nologin\n' > /out/passwd \
    && printf 'relay:x:65532:\n' > /out/group

FROM scratch

WORKDIR /app
COPY --from=builder /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=builder /out/passwd /etc/passwd
COPY --from=builder /out/group /etc/group
COPY --from=builder /out/gmail-relay /app/gmail-relay

USER relay
EXPOSE 8082
ENTRYPOINT ["/app/gmail-relay"]
