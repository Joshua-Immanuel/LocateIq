"""1D Kalman filter for noisy RSSI."""


class KalmanRSSI:
    def __init__(self, process_var=0.01, measurement_var=4.0):
        self.Q = process_var       # how fast true RSSI changes
        self.R = measurement_var   # how noisy each sample is
        self.x = None              # estimate
        self.P = 1.0               # error covariance

    def update(self, z):
        if self.x is None:
            self.x = z
            return z
        # predict
        P_pred = self.P + self.Q
        # update
        K = P_pred / (P_pred + self.R)      # Kalman gain
        self.x = self.x + K * (z - self.x)
        self.P = (1 - K) * P_pred
        return self.x