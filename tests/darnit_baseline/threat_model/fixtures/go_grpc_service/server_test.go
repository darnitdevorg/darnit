package main

import (
	"testing"

	"google.golang.org/grpc"
	pb "example.com/app/pb"
)

func TestServerRegistration(t *testing.T) {
	s := grpc.NewServer()
	pb.RegisterTestOnlyServer(s, &greeterServer{})
}
