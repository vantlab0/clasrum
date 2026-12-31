import 'package:clasrum/core/formatters.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('clockDuration formats short and long durations', () {
    expect(clockDuration(-5), '00:00');
    expect(clockDuration(65), '01:05');
    expect(clockDuration(3661), '1:01:01');
  });

  test('spentLabel formats compact spent time', () {
    expect(spentLabel(-1), '0s');
    expect(spentLabel(45), '45s');
    expect(spentLabel(201), '3m 21s');
    expect(spentLabel(12 * 60), '12m 0s');
    expect(spentLabel(80 * 60), '1h 20m 0s');
    expect(spentLabel(3661), '1h 1m 1s');
  });

  test('compactTokens formats counts compactly', () {
    expect(compactTokens(950), '950');
    expect(compactTokens(12300), '12.3k');
    expect(compactTokens(1200000), '1.2M');
  });

  test('percentLabel accepts fractions and legacy percentages', () {
    expect(percentLabel(0.42), '42%');
    expect(percentLabel(42), '42%');
    expect(percentLabel(150), '100%');
  });
}
