"""Application entry point — wires all dependencies and starts Flask."""
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from config.settings import validate_required
validate_required()

from interface.api.routes import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(__import__("os").getenv("PORT", "5000")), debug=False)
