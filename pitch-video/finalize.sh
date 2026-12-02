#!/bin/zsh
# Mux score, make silent copy and per-scene clicker clips (each ends on a 2 s hold of its last frame).
set -e
cd "$(dirname "$0")/.."
RAW=out/_video_silent_raw.mp4; A=pitch-video/audio/score.wav
TAGS=(-colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv)
ffmpeg -loglevel error -y -i $RAW -i $A -map 0:v -map 1:a -c:v libx264 -preset medium -crf 16 -pix_fmt yuv420p -r 30 $TAGS -x264-params "colorprim=bt709:transfer=bt709:colormatrix=bt709" -c:a aac -b:a 192k -ar 48000 -ac 2 -shortest -movflags +faststart out/unidocai-pitch.mp4
ffmpeg -loglevel error -y -i out/unidocai-pitch.mp4 -map 0:v -c:v copy -an -movflags +faststart out/unidocai-pitch-silent.mp4
mkdir -p out/unidocai-scenes
B=(0 13 36 48 106 129 150 165)
for i in 1 2 3 4 5 6 7; do
  s=${B[$i]}; e=${B[$((i+1))]}; d=$((e - s)); n=$(printf "%02d" $i)
  ffmpeg -loglevel error -y -ss $s -t $d -i out/unidocai-pitch.mp4 \
    -vf "tpad=stop_mode=clone:stop_duration=2" -af "afade=t=in:d=0.05,afade=t=out:st=$((d - 0.6)):d=0.6,apad=pad_dur=2" \
    -c:v libx264 -preset medium -crf 16 -pix_fmt yuv420p -r 30 $TAGS -x264-params "colorprim=bt709:transfer=bt709:colormatrix=bt709" \
    -c:a aac -b:a 192k -ar 48000 -ac 2 -movflags +faststart out/unidocai-scenes/scene-$n.mp4
done
ls -la out out/unidocai-scenes
