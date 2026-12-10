package consumers

import "github.com/nats-io/nats.go"

func startNATS(nc *nats.Conn) {
	_, _ = nc.Subscribe("updates", func(m *nats.Msg) {})
	_, _ = nc.QueueSubscribe("jobs", "workers", handleJob)

	// Publisher call — must NOT be discovered as a consumer entry point.
	_ = nc.Publish("updates", []byte("hello"))
}

func handleJob(m *nats.Msg) {}
