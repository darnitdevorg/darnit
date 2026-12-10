package main

import (
	"os"

	"gopkg.in/alecthomas/kingpin.v2"
)

func main() {
	app := kingpin.New("chat", "A command-line chat application.")
	app.Flag("debug", "Enable debug mode.").Bool()

	app.Command("register", "Register a new user.").Action(runRegister)
	post := app.Command("post", "Post a message.")
	post.Command("image", "Post an image.").Action(runPostImage)

	kingpin.MustParse(app.Parse(os.Args[1:]))
}

func runRegister(c *kingpin.ParseContext) error  { return nil }
func runPostImage(c *kingpin.ParseContext) error { return nil }
