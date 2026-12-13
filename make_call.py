import os
import plivo
from dotenv import load_dotenv

load_dotenv()

client = plivo.RestClient(
    os.getenv("PLIVO_AUTH_ID"),
    os.getenv("PLIVO_AUTH_TOKEN"),
)

response = client.calls.create(
    from_="+918031008638",
    to_="+918078328581",
    answer_url="https://pink-herself-frozen-batman.trycloudflare.com/answer",  # Update if tunnel restarted
    answer_method="POST",
)

print(response)
