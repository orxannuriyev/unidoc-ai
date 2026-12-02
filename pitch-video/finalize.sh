#!/bin/zsh
# Mix VO render + music bed, make silent copy, and per-scene clicker clips (2 s hold each).
set -e
cd "$(dirname "$0")/.."
RAW=out/_raw.mp4; BED=pitch-video/audio/bed150.wav
X=(-colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv -x264-params "colorprim=bt709:transfer=bt709:colormatrix=bt709")
ffmpeg -loglevel error -y -i $RAW -i $BED -filter_complex "[0:a]volume=1.0[v];[1:a]volume=0.9[m];[v][m]amix=inputs=2:normalize=0,loudnorm=I=-18:TP=-1.5:LRA=11[a]" -map 0:v -map "[a]" -c:v libx264 -preset medium -crf 16 -pix_fmt yuv420p -r 30 $X -c:a aac -b:a 192k -ar 48000 -ac 2 -t 150 -movflags +faststart out/unidocai-pitch.mp4
ffmpeg -loglevel error -y -i out/unidocai-pitch.mp4 -map 0:v -c:v copy -an -movflags +faststart out/unidocai-pitch-silent.mp4
mkdir -p out/unidocai-scenes; rm -f out/unidocai-scenes/*.mp4
B=(0 12 28 36 106 120 136 150)
for i in 1 2 3 4 5 6 7; do
  s=${B[$i]}; e=${B[$((i+1))]}; d=$((e - s)); n=$(printf "%02d" $i)
  ffmpeg -loglevel error -y -ss $s -t $d -i out/unidocai-pitch.mp4 -vf "tpad=stop_mode=clone:stop_duration=2" -af "afade=t=in:d=0.05,afade=t=out:st=$((d - 0.5)):d=0.5,apad=pad_dur=2" -c:v libx264 -preset veryfast -crf 16 -pix_fmt yuv420p -r 30 $X -c:a aac -b:a 192k -ar 48000 -ac 2 -movflags +faststart out/unidocai-scenes/scene-$n.mp4
done
