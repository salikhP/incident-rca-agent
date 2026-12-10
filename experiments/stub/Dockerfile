# Стенд-заглушка (контекст сборки: папка experiments/)
FROM golang:1.24-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
COPY . .
RUN CGO_ENABLED=0 go build -o /stubstand ./cmd/stubstand

FROM alpine:3.20
COPY --from=build /stubstand /stubstand
ENTRYPOINT ["/stubstand"]
