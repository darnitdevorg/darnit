package main

import (
	"os"
	"os/exec"

	"github.com/urfave/cli/v2"
)

func main() {
	app := &cli.App{
		Name:   "ctl",
		Usage:  "Control plane CLI",
		Before: checkEnv,
		Commands: []*cli.Command{
			{
				Name:   "serve",
				Usage:  "Start the server",
				Action: runServe,
				Subcommands: []*cli.Command{
					{
						Name:   "start",
						Usage:  "Start daemon",
						Action: runStart,
					},
				},
			},
			migrateCmd(),
		},
	}
	_ = app.Run(os.Args)
}

func migrateCmd() *cli.Command {
	return &cli.Command{
		Name:   "migrate",
		Usage:  "Run database migrations",
		Action: runMigrate,
	}
}

func checkEnv(c *cli.Context) error { return nil }
func runServe(c *cli.Context) error {
	return exec.Command("sh", "-c", "echo serve").Run()
}
func runStart(c *cli.Context) error   { return nil }
func runMigrate(c *cli.Context) error { return nil }
func formatConfig(s string) string    { return s }
