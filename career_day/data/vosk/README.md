Vosk is the module responsible for speech recognition.

### Download Vosk model(s)
- Download from https://alphacephei.com/vosk/models
- Unpack into this directory
- Configure the model name in `config.toml` under [voice.config.vosk_model]

#### Model Recommendations based on System RAM:
- Less than 32 GB RAM: `vosk-small-en`
- At least 32 GB RAM: `vosk-model-en`
- At least 64 GB RAM: `vosk-model-en-giga`
