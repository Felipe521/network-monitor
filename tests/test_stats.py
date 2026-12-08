import unittest

from netmon import stats


class BasicStats(unittest.TestCase):
    def test_mean_and_median(self):
        self.assertIsNone(stats.mean([]))
        self.assertEqual(stats.mean([10, 20, 30]), 20)
        self.assertIsNone(stats.median([]))
        self.assertEqual(stats.median([5, 1, 9]), 5)
        self.assertEqual(stats.median([4, 1, 9, 6]), 5.0)

    def test_percentile_interpolates(self):
        values = [1, 2, 3, 4, 5]
        self.assertEqual(stats.percentile(values, 50), 3)
        self.assertAlmostEqual(stats.percentile(values, 95), 4.8)
        self.assertEqual(stats.percentile([7], 95), 7)
        self.assertIsNone(stats.percentile([], 95))

    def test_jitter_is_mean_of_consecutive_differences(self):
        self.assertEqual(stats.jitter([10, 12, 9]), 2.5)

    def test_jitter_ignores_pairs_with_a_lost_packet(self):
        # 10→perdido e perdido→20 não contam; só 20→22.
        self.assertEqual(stats.jitter([10, None, 20, 22]), 2.0)

    def test_jitter_needs_two_consecutive_replies(self):
        self.assertIsNone(stats.jitter([]))
        self.assertIsNone(stats.jitter([10]))
        self.assertIsNone(stats.jitter([10, None, 12]))

    def test_loss_pct(self):
        self.assertIsNone(stats.loss_pct(0, 0))
        self.assertEqual(stats.loss_pct(10, 9), 10.0)
        self.assertEqual(stats.loss_pct(10, 0), 100.0)
        self.assertEqual(stats.loss_pct(10, 12), 0.0)


class BrazilianNumbers(unittest.TestCase):
    def test_decimal_comma(self):
        self.assertEqual(stats.br(3.26), "3,3")
        self.assertEqual(stats.br(99.5, 2), "99,50")
        self.assertEqual(stats.br(12, 0), "12")

    def test_compact_number_keeps_only_needed_digits(self):
        self.assertEqual(stats.br_g(2.0), "2")
        self.assertEqual(stats.br_g(2.5), "2,5")
        self.assertEqual(stats.br_g(500), "500")


class QualityScore(unittest.TestCase):
    def test_good_connection_scores_100(self):
        self.assertEqual(stats.quality_score(20, 2, 0), (100, "excelente", "Excelente"))

    def test_offline_is_zero(self):
        self.assertEqual(stats.quality_score(20, 2, 0, online=False), (0, "offline", "Sem conexão"))

    def test_no_data_gives_no_score(self):
        score, key, _ = stats.quality_score(None, None, None)
        self.assertIsNone(score)
        self.assertEqual(key, "indisponivel")

    def test_penalties_follow_the_documented_formula(self):
        # latência 165 ms → metade da rampa 30..300 → 15 pontos
        self.assertEqual(stats.quality_score(165, 0, 0)[0], 85)
        # perda 2,5 % → metade da rampa 0..5 → 25 pontos
        self.assertEqual(stats.quality_score(20, 0, 2.5)[0], 75)
        # jitter 27,5 ms → metade da rampa 5..50 → 10 pontos
        self.assertEqual(stats.quality_score(20, 27.5, 0)[0], 90)

    def test_worst_case_is_zero_and_critical(self):
        self.assertEqual(stats.quality_score(400, 80, 20), (0, "critica", "Crítica"))

    def test_labels_by_range(self):
        self.assertEqual(stats.quality_score(165, 0, 0)[1], "boa")
        self.assertEqual(stats.quality_score(20, 0, 4)[1], "regular")      # 60
        self.assertEqual(stats.quality_score(300, 0, 4)[1], "ruim")        # 30


class Episodes(unittest.TestCase):
    def test_groups_consecutive_hits_and_tracks_the_worst(self):
        points = [(0, 1), (1000, 200), (2000, 250), (3000, 1), (60000, 300)]
        eps = stats.episodes(points, lambda v: v >= 100, max_gap_ms=5000)
        self.assertEqual(len(eps), 2)
        self.assertEqual((eps[0]["start"], eps[0]["end"], eps[0]["count"]), (1000, 2000, 2))
        self.assertEqual((eps[0]["worst"], eps[0]["worst_ts"]), (250, 2000))
        self.assertEqual(eps[1]["start"], 60000)

    def test_missing_values_never_count_as_hits(self):
        self.assertEqual(stats.episodes([(0, None), (1000, None)], lambda v: v >= 1, 5000), [])


if __name__ == "__main__":
    unittest.main()
