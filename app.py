"""Entry point — thin launcher only. All logic lives in gold_trading/."""
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from gold_trading.interface.api.routes import create_app

app = create_app()

if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 5000))
    print(f"Gold Trade Dashboard  ->  http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)
