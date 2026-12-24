package main

import (
	"net/http"

	"github.com/nats-io/nats.go"
	"github.com/spf13/cobra"
	"google.golang.org/grpc"
	pb "example.com/mixed/pb"
)

type metricsSrv struct{}

func main() {
	http.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) {})
	_ = &cobra.Command{Use: "serve", Short: "Run mixed server"}
}

func register(s *grpc.Server, nc *nats.Conn) {
	pb.RegisterMetricsServer(s, &metricsSrv{})
	_, _ = nc.Subscribe("alerts", func(m *nats.Msg) {})
}
