import unittest
from scoring import Listing, score, rank

class ScoringTests(unittest.TestCase):
    def test_owner_priority(self):
        owner = Listing("demo", "1", "apartment", 90000, seller_type="owner")
        agent = Listing("demo", "2", "apartment", 90000, seller_type="agent")
        self.assertGreater(score(owner)["score"], score(agent)["score"])

    def test_price_reduction(self):
        item = Listing("demo", "1", "house", 90000, 60, 100000)
        self.assertIn("Observed price reduction", score(item)["reasons"])

    def test_duplicate(self):
        item = Listing("demo", "1", "house", 90000)
        self.assertEqual(len(rank([item, item])), 1)

    def test_contact_default(self):
        self.assertFalse(score(Listing("demo", "1", "house", 90000))["contact_allowed"])

    def test_invalid_price(self):
        with self.assertRaises(ValueError):
            score(Listing("demo", "1", "house", 0))

if __name__ == "__main__":
    unittest.main()
