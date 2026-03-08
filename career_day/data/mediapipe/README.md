MediaPipe is the module responsible for video object recognition. Specifically, this project used MediaPipe Pose Landmarker to identify a general skeletal structure of the presenter's body.

### Download Pose Landmarker model(s)
- Recommended model is `Pose landmarker (Heavy)`
- Download from https://ai.google.dev/edge/mediapipe/solutions/vision/pose_landmarker#pose_landmarker_model
- Save into this directory.
- Configure the model name in `config.toml` under [video.config.mediapipe_pose_model]
