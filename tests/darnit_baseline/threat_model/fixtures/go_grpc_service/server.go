package main

import (
	"context"
	"net"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	pb "example.com/app/pb"
)

type greeterServer struct{}
type adminServer struct{}

func authInterceptor(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
	return handler(ctx, req)
}

func startServer(lis net.Listener, creds credentials.TransportCredentials) {
	s := grpc.NewServer(
		grpc.UnaryInterceptor(authInterceptor),
		grpc.Creds(creds),
	)
	pb.RegisterGreeterServer(s, &greeterServer{})
	pb.RegisterAdminServer(s, &adminServer{})
	_ = s.Serve(lis)
}

func callClient(conn *grpc.ClientConn) {
	// Outbound client — must NOT be discovered as a server entry point.
	_ = pb.NewGreeterClient(conn)
}
