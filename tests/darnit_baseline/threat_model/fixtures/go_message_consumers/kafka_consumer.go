package consumers

import (
	"context"

	"github.com/IBM/sarama"
	"github.com/segmentio/kafka-go"
)

type orderHandler struct{}

func startKafka(ctx context.Context, cg sarama.ConsumerGroup, producer sarama.SyncProducer) {
	_ = cg.Consume(ctx, []string{"orders", "returns"}, &orderHandler{})
	r := kafka.NewReader(kafka.ReaderConfig{Topic: "events"})
	_, _ = r.ReadMessage(ctx)

	// Producer call — must NOT be discovered as a consumer entry point.
	_, _, _ = producer.SendMessage(&sarama.ProducerMessage{Topic: "outbound"})
}
