package consumers

import (
	"context"

	"github.com/segmentio/kafka-go"
	"github.com/twmb/franz-go/pkg/kgo"
)

// Client/reader construction without any ReadMessage/FetchMessage/PollFetches
// call — must NOT be reported as a verified message handler.
func initOnly(ctx context.Context) {
	_ = kafka.NewReader(kafka.ReaderConfig{Topic: "init-only-reader"})
	cl, _ := kgo.NewClient(
		kgo.SeedBrokers("localhost:9092"),
		kgo.ConsumeTopics("init-only-kgo"),
	)
	cl.Produce(ctx, &kgo.Record{Topic: "outbound"}, nil)
}
