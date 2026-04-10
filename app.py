from typing import Any

from fastapi import FastAPI
import uvicorn

from agents import SmartCareerAgent

class SmartAgentApp:
    def __init__(self):
        self.agent = SmartCareerAgent()

    def run(self, query):
        return self.agent.respond(query)


app_instance = SmartAgentApp()


app = FastAPI(title="Smart Career Advisor API")


@app.get("/")
def root() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/predict")
def predict(input_data: dict[str, Any]) -> dict[str, Any]:
    query = input_data.get("query", "")
    result = app_instance.run(query)
    return {"output": result}


@app.get("/reset")
@app.post("/reset")
def reset() -> dict[str, str]:
    global app_instance
    app_instance = SmartAgentApp()
    return {"status": "reset successful"}


def server() -> None:
    uvicorn.run("app:app", host="0.0.0.0", port=8000)
