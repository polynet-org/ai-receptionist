from fastapi import FastAPI, Response
from plivo import plivoxml
import uvicorn

app = FastAPI()


@app.api_route("/forward", methods=["GET", "POST"])
async def forward_call():
    resp = plivoxml.ResponseElement()
    dial = plivoxml.DialElement()
    dial.add(plivoxml.NumberElement("+918078328581"))
    resp.add(dial)
    return Response(content=resp.to_string(), media_type="application/xml")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
