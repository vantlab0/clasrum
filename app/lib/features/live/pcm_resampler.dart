import 'dart:typed_data';

/// Streaming linear PCM resampler with carried interpolation state.
///
/// Resampling each incoming chunk independently restarts the interpolation
/// phase at every buffer boundary: the last sample of one buffer and the
/// first of the next are then unrelated, which is audible as a click on
/// every chunk when the output device runs at a different rate than the
/// PCM (e.g. 24 kHz tutor audio on a 44.1/48 kHz AudioContext).
///
/// This resampler keeps the fractional source position and the source
/// samples before the current chunk, so the output is one continuous
/// waveform across chunk boundaries regardless of the input chunking.
class PcmResampler {
  PcmResampler({required this.sourceRate, required this.targetRate})
      : assert(sourceRate > 0),
        assert(targetRate > 0);

  final int sourceRate;
  final int targetRate;

  double get _step => sourceRate / targetRate;

  /// Fractional source position of the next output sample, relative to the
  /// start of the next input chunk (negative values reach into [_history]).
  double _position = 0.0;
  final List<double> _history = <double>[];

  /// Drop all carried state, e.g. after a stop or a device change.
  void reset() {
    _position = 0.0;
    _history.clear();
  }

  /// Resamples one chunk. Output is continuous with the previous call.
  Float32List process(Float32List input) {
    if (input.isEmpty) return Float32List(0);
    final step = _step;
    final output = <double>[];
    var position = _position;
    // Need both neighbours inside this chunk; the last fractional step is
    // deferred to the next chunk where its right neighbour is known.
    while (position + 1 < input.length) {
      final index = position.floor();
      final fraction = position - index;
      final first = _sampleAt(index, input);
      final second = _sampleAt(index + 1, input);
      output.add(first + (second - first) * fraction);
      position += step;
    }
    _position = position - input.length;
    final keep = step.ceil() + 2;
    _history.addAll(input);
    if (_history.length > keep) {
      _history.removeRange(0, _history.length - keep);
    }
    return Float32List.fromList(output);
  }

  double _sampleAt(int index, Float32List input) {
    if (index >= 0 && index < input.length) return input[index];
    final historyIndex = _history.length + index;
    if (historyIndex >= 0 && historyIndex < _history.length) {
      return _history[historyIndex];
    }
    return _history.isNotEmpty ? _history.first : 0.0;
  }
}
