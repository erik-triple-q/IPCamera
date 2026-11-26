from ollama import chat

response = chat(
    model='inkling-2-mini',
    messages=[{'role': 'user', 'content': 'Hello!'}],
)
print(response.message.content)