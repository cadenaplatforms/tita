package tools

import (
	"errors"

	mcplib "github.com/mark3labs/mcp-go/mcp"
)

func webBackendToolOption() mcplib.ToolOption {
	return mcplib.WithString("web_backend",
		mcplib.Description("Web search provider for this call. Set to 'tavily' only when the user asks for Tavily, or to 'brave' when the user asks for Brave. Both require their provider's API key. Omit, leave blank, or use 'auto' for automatic selection."),
		mcplib.Enum("", "auto", "brave", "tavily"),
	)
}

func webBackendFlags(args map[string]any) ([]string, error) {
	raw, ok := args["web_backend"]
	if !ok {
		return nil, nil
	}
	backend, ok := raw.(string)
	if !ok {
		return nil, errors.New("web_backend must be a string")
	}
	switch backend {
	case "", "auto":
		return nil, nil
	case "brave", "tavily":
		return []string{"--web-backend", backend}, nil
	default:
		return nil, errors.New("web_backend must be 'auto', 'brave', 'tavily', or blank")
	}
}
