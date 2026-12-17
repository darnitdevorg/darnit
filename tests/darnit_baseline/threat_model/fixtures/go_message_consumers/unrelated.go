package consumers

// Unrelated local event bus — no Kafka/NATS/SQS/PubSub import.
// Must NOT produce any MESSAGE_HANDLER entry points.
type localBus struct{}

func (b *localBus) Subscribe(topic string, fn func()) {}

func initBus() {
	b := &localBus{}
	b.Subscribe("local-events", func() {})
}
