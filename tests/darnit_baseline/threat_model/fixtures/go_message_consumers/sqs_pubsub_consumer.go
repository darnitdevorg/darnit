package consumers

import (
	"context"

	"cloud.google.com/go/pubsub"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/sqs"
)

func pollSQS(ctx context.Context, client *sqs.Client) {
	_, _ = client.ReceiveMessage(ctx, &sqs.ReceiveMessageInput{
		QueueUrl: aws.String("https://sqs.us-east-1.amazonaws.com/123456/orders"),
	})
	// Producer call — must NOT be discovered.
	_, _ = client.SendMessage(ctx, &sqs.SendMessageInput{})
}

func listenPubSub(ctx context.Context, ordersSub *pubsub.Subscription, topic *pubsub.Topic) {
	_ = ordersSub.Receive(ctx, func(ctx context.Context, m *pubsub.Message) {
		m.Ack()
	})
	// Publisher call — must NOT be discovered.
	_ = topic.Publish(ctx, &pubsub.Message{Data: []byte("hi")})
}
